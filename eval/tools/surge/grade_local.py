"""Self-hosted grader viability harness — W8-2 step 4 lane C (owner ruling 3, 2026-09-13).

The Opus grading lanes read a whole SHARD as an agent. This module reads the SAME blind units and
sends **one unit per request** to an OpenAI-compatible chat endpoint, with the pinned
``rubric-grader.md`` as the ``system`` message and the unit JSON as the ``user`` message. The two
readings therefore differ in **model AND framing** — every comparison this lane feeds
(:mod:`surge.grader_agreement`) is labelled that way and nothing here claims otherwise.

**Report-only** (D-IMPL-278 decision 1): no bar, no PASS/FAIL, no ``km.strata_gates`` row. This
file emits grader rows and counts.

**Locality (NFR-1) is mechanised**: :func:`refuse_offnet_host` refuses any endpoint host that is
not loopback, RFC-1918 / link-local, or a ``.local`` mDNS name. A bare DNS name is refused too —
name it by IP or by its ``.local`` name in the runline. The client is built with
``trust_env=False`` (Fable MINOR-1) so an ``HTTP_PROXY`` / ``HTTPS_PROXY`` / ``ALL_PROXY``
variable cannot route a unit to a host the refusal never saw. **Two residuals, recorded not
mechanised** (Fable NOTE-4): a ``.local`` name is trusted by NAME — ``/etc/hosts`` decides the
address on this box (``gpu-host.local`` is pinned there) — and an RFC-1918 address is trusted to be
this network's.

**The output is what the fold eats.** Each shard produces ONE lane file of grader rows in
``--out-dir``; a valid reading is a :class:`surge.grade_fold.GraderRow`, and anything that cannot
be turned into one after ONE retry becomes ``{"grading_id": …, "refused": "<reason>"}`` — the
grader's own refusal, which :mod:`surge.grade_fold` counts into the coverage identity. The run
HEADER (grader model, endpoint host, rubric sha, width, start) is written to ``header.json``
BESIDE the lane files, never into them: a shard file is units only and a header row would break
the nonce rejoin.

**Fan-out** (OI-390): a thread pool of ``--width`` (default DERIVED from km-dispatch at run time, fallback 8 —
R-109-13), per-request timeout 300 s, the
in-flight count logged every 5 s. ``--fake`` swaps in a deterministic offline stub so every code
path can be dry-run without an endpoint.

**Diagnostics the header must carry** (Fable MINOR-2/5, NOTE-8): an HTTP error keeps the response
BODY (a 400 for "context length exceeded" is not the same failure as a 400 for an unknown body
key); a reply whose ``finish_reason`` is not ``stop`` is rejected as such rather than as
"not valid JSON", and every ``finish_reason`` seen is counted in the header; the first reply's own
``model`` field is recorded as ``served_model`` beside the env's ``grader_model``; and the header
carries ``code_sha`` / ``worktree_clean`` / ``retry_prompt_sha256`` because the harness (the
system framing AND the retry prompt) is part of the instrument. ``temperature 0`` without a seed
on a batched serve is not byte-stable (OI-69) — the header says so in ``determinism``.

CLI::

    python -m surge.grade_local --shards run1/grade/shards/*.jsonl --out-dir grader-local/lanes
    python -m surge.grade_local --shards … --out-dir … --fake        # offline stub
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from pydantic import ValidationError

from km.common.bounded_run import FALLBACK_WIDTH, WidthReading, default_width
from surge.citecheck import read_jsonl, write_jsonl
from surge.grade_fold import LANGUAGE_CONFIRM_VALUES, FoldRefusal, GraderRow, _conditional_checks
from surge.grade_prep import RUBRIC_PATH, grader_rubric_sha

LOG = logging.getLogger("surge.grade_local")

ENV_BASE_URL = "KM_GRADER_BASE_URL"
ENV_MODEL = "KM_GRADER_MODEL"
ENV_API_KEY = "KM_GRADER_API_KEY"

#: One unit per request; the rubric's own output block is a single small object.
MAX_TOKENS = 1024
TEMPERATURE = 0.0
#: Per-request read timeout (the plan's 300 s).
REQUEST_TIMEOUT_S = 300.0
#: R-109-13 (OI-419): the DEFAULT width is derived at run time from km-dispatch
#: (``km.common.bounded_run.default_width`` over the grader's model alias); this is only its
#: fallback, and the default of the ``grade_shards`` library call.
DEFAULT_WIDTH = FALLBACK_WIDTH
#: The OI-390 in-flight log cadence.
INFLIGHT_LOG_EVERY_S = 5.0
#: OI-403 (session 106): a reply cut at the cap is retried ONCE at ``ESCALATION_FACTOR`` × the base
#: budget (CLI default; ``--escalate-max-tokens`` overrides, ``0`` switches it off). The frozen
#: census (``eval/reports/session-106/lane-grader/01-cap-census.json``) found the cap refusals are
#: NOT the largest units and that 172 of 217 first-draw cap hits finished under the SAME budget on
#: the second draw, so the rule keys on the reply's own ``finish_reason``, never on unit size. The
#: factor is NOT measured — no frozen log carries token usage; the header now records it.
ESCALATION_FACTOR = 4
#: Head-room kept below ``--max-model-len`` when the escalated budget is clamped to the window
#: (vLLM refuses a request whose prompt + ``max_tokens`` exceeds the window with an HTTP 400).
WINDOW_MARGIN_TOKENS = 256

FAKE_MODEL = "fake-local-grader"


@dataclass(frozen=True)
class ChatReply:
    """One assistant reply, with the two diagnostics a bare string throws away (Fable MINOR-2)."""

    content: str
    finish_reason: str | None = None
    #: The ``model`` the serve itself named — the self-attestation NOTE-7 asks for, free.
    model: str | None = None
    #: Length of ``message.reasoning_content`` when the serve returned one (a reasoning model
    #: behind a parser), else 0 — session 85: the first judge-host smoke hit the cap twice with
    #: nothing recorded about WHERE the tokens went. Never read for grading; a diagnostic only.
    reasoning_chars: int = 0
    #: The serve's ``usage`` block, when it sent one (OI-403: the frozen session-85/86/87 logs
    #: carry no token usage at all, so no budget could be sized from them in tokens).
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


#: A chat client: messages in, an assistant reply out. A client may return a bare string (the
#: test doubles do); :func:`as_reply` normalises it and the finish-reason arm then does nothing.
#: A client that supports the OI-403 escalation also accepts a ``max_tokens=`` keyword; it is
#: passed ONLY on an escalated attempt, so a messages-only client works wherever nothing escalates.
ChatClient = Callable[..., ChatReply | str]


def as_reply(value: ChatReply | str) -> ChatReply:
    return value if isinstance(value, ChatReply) else ChatReply(content=str(value))


#: The retry prompt is a SECOND prompt and therefore part of the instrument: its sha is recorded.
RETRY_PROMPT = (
    "That reply was rejected: {reason}\n"
    "Emit ONE JSON object for this unit and nothing else — no prose, no "
    "code fence. Copy the grading_id verbatim."
)


def retry_prompt_sha256() -> str:
    return hashlib.sha256(RETRY_PROMPT.encode("utf-8")).hexdigest()


def code_provenance(repo: Path | None = None) -> dict[str, Any]:
    """``code_sha`` + ``worktree_clean`` for the header (§7 MINOR-6, Fable MINOR-5)."""
    root = Path(repo) if repo is not None else Path(__file__).resolve().parents[2]

    def _git(*args: str) -> str | None:
        try:
            out = subprocess.run(
                ["git", "-C", str(root), *args], capture_output=True, text=True, timeout=15
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return out.stdout.strip() if out.returncode == 0 else None

    sha = _git("rev-parse", "HEAD")
    status = _git("status", "--porcelain")
    return {
        "code_sha": sha,
        "worktree_clean": (status == "") if status is not None else None,
    }


class EndpointRefusal(RuntimeError):
    """The endpoint is off-network, or its env is not set. Exit 4, naming the reason."""


class ReplyInvalid(RuntimeError):
    """A reply that is not a valid :class:`GraderRow` for THIS unit."""


# --------------------------------------------------------------------------- locality (NFR-1)


def _resolve(host: str) -> list[str]:
    """Every address ``host`` resolves to (empty when it does not resolve). Module-level so a
    test can substitute it; the ONLY name resolution this module performs."""
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return []
    return sorted({str(info[4][0]) for info in infos})


def _is_onnet(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return addr.is_loopback or addr.is_private or addr.is_link_local


def refuse_offnet_host(base_url: str, *, allow_offnet_ruling: str = "") -> tuple[str, dict | None]:
    """Return ``(host, offnet_override)`` for ``base_url``, or raise if it is off-network.

    Accepted: loopback, RFC-1918 (10/8, 172.16/12, 192.168/16), link-local, unique-local IPv6,
    the literal ``localhost``, and a ``*.local`` mDNS name — **only if it RESOLVES to such an
    address** (session 85: a ``.local`` name pinned in /etc/hosts to a public address is
    off-network; the suffix is not locality, the resolved address is). Everything else is
    refused — a public DNS name and a bare unqualified name alike, because a grading unit
    carries corpus content and NFR-1 lets none of it leave the network.

    ``allow_offnet_ruling`` (session 85, owner ruling 2026-09-13 on the `judge-host.local`
    endpoint — "a trusted endpoint under our control"): a NON-EMPTY owner ruling text lets a
    ``.local`` name that resolves publicly through, and the returned ``offnet_override``
    records the resolved addresses and the ruling verbatim so the run header carries it. An
    empty ruling never overrides anything; a public IP literal or a non-``.local`` name is
    never overridable — the ruling covers a named, controlled host, not a route.
    """
    parsed = urlparse(base_url)
    if parsed.scheme not in ("http", "https"):
        raise EndpointRefusal(f"{ENV_BASE_URL} must be an http(s) URL, got {base_url!r}")
    host = parsed.hostname or ""
    if not host:
        raise EndpointRefusal(f"{ENV_BASE_URL} carries no host: {base_url!r}")
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        lowered = host.lower()
        if lowered == "localhost":
            return host, None
        if not lowered.endswith(".local"):
            raise EndpointRefusal(
                f"grader endpoint host {host!r} is not loopback, not RFC-1918 and not a .local "
                "name — NFR-1 forbids sending corpus content off-network. Name the host by its "
                "private IP or its .local mDNS name."
            ) from None
        resolved = _resolve(host)
        if not resolved:
            raise EndpointRefusal(
                f"grader endpoint host {host!r} does not resolve inside this container — pin it "
                "in /etc/hosts (mDNS does not resolve in the LXC)"
            ) from None
        public = [a for a in resolved if not _is_onnet(ipaddress.ip_address(a))]
        if not public:
            return host, None
        if allow_offnet_ruling.strip():
            return host, {"resolved": resolved, "ruling": allow_offnet_ruling.strip()}
        raise EndpointRefusal(
            f"grader endpoint host {host!r} resolves to a PUBLIC address ({', '.join(public)}) — "
            "NFR-1 forbids sending corpus content off-network. Either name a private route or "
            "pass --allow-offnet-ruling '<the owner's ruling, verbatim>' (recorded in the header)."
        ) from None
    if _is_onnet(addr):
        return host, None
    raise EndpointRefusal(
        f"grader endpoint address {host} is not loopback / RFC-1918 / link-local (NFR-1)"
    )


@dataclass(frozen=True)
class GraderEndpoint:
    base_url: str
    model: str
    api_key: str
    host: str
    #: ``None`` on an on-network endpoint; on an owner-ruled off-network `.local` host, the
    #: resolved addresses and the ruling text (goes into the run header verbatim).
    offnet_override: dict | None = None


def endpoint_from_env(
    env: Mapping[str, str] | None = None, *, allow_offnet_ruling: str = ""
) -> GraderEndpoint:
    """Read the three env vars and refuse an off-network or half-set endpoint (see
    :func:`refuse_offnet_host` for the one owner-ruled override)."""
    env = os.environ if env is None else env
    base_url = (env.get(ENV_BASE_URL) or "").strip()
    model = (env.get(ENV_MODEL) or "").strip()
    if not base_url:
        raise EndpointRefusal(f"{ENV_BASE_URL} is not set (and --fake was not passed)")
    if not model:
        raise EndpointRefusal(f"{ENV_MODEL} is not set (and --fake was not passed)")
    host, override = refuse_offnet_host(base_url, allow_offnet_ruling=allow_offnet_ruling)
    return GraderEndpoint(
        base_url=base_url.rstrip("/"),
        model=model,
        api_key=(env.get(ENV_API_KEY) or "").strip(),
        host=host,
        offnet_override=override,
    )


# --------------------------------------------------------------------------- the reply contract


def unit_entry(unit: Mapping[str, Any]) -> dict[str, Any]:
    """The registry-shaped entry the fold's conditional rules read, derived from the UNIT.

    ``grade_prep`` writes the registry's ``language_method`` from the same citecheck block the
    unit carries, so a unit alone is enough to run the fold's conditional checks here — one
    request earlier than the fold would, which is the point: a conditional violation becomes a
    retry, and then a counted refusal, instead of refusing the whole fold.
    """
    citecheck = unit.get("citecheck") or {}
    language = citecheck.get("answer_language") or {}
    return {
        "answerable": bool(unit.get("answerable")),
        "language_method": language.get("method", "unmeasurable"),
    }


def _strip_fence(text: str) -> str:
    """Drop a leading ``` fence and everything from its CLOSING fence on.

    Fable NOTE-1: the old ``while … break`` was a no-op, so a fence followed by trailing prose
    kept the closing fence inside the body and the JSON parse failed. Cutting at the LAST closing
    fence is what a chatty grader actually needs.
    """
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.splitlines()[1:]
    closing = next((i for i, line in enumerate(lines) if line.strip().startswith("```")), None)
    if closing is not None:
        lines = lines[:closing]
    return "\n".join(lines).strip()


def validate_reply(text: str, unit: Mapping[str, Any]) -> dict[str, Any]:
    """Parse + validate ONE reply into a fold-ready grader row, or raise :class:`ReplyInvalid`."""
    gid = str(unit.get("grading_id", ""))
    body = _strip_fence(text)
    if not body:
        raise ReplyInvalid("the reply was empty")
    try:
        obj = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ReplyInvalid(f"the reply is not valid JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise ReplyInvalid("the reply is not a JSON object")
    if str(obj.get("grading_id", "")) != gid:
        raise ReplyInvalid(
            f"grading_id {obj.get('grading_id')!r} is not this unit's id {gid!r} — copy it verbatim"
        )
    if "refused" in obj:
        # The grader's own refusal, in the shape the fold accepts.
        reason = str(obj.get("refused") or "").strip()
        if not reason or set(obj) - {"grading_id", "refused"}:
            raise ReplyInvalid(
                'a refusal is exactly {"grading_id": "<id>", "refused": "<one short reason>"}'
            )
        return {"grading_id": gid, "refused": reason}
    try:
        row = GraderRow.model_validate(obj)
    except ValidationError as exc:
        raise ReplyInvalid(f"schema-invalid grader row: {exc}") from exc
    try:
        _conditional_checks(row, unit_entry(unit))
    except FoldRefusal as exc:
        raise ReplyInvalid(f"conditional rule: {exc}") from exc
    return row.model_dump()


def _messages(unit: Mapping[str, Any], rubric: str) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": rubric},
        {"role": "user", "content": json.dumps(unit, ensure_ascii=False, sort_keys=True)},
    ]


@dataclass
class UnitMeta:
    """What one unit's grading says about the SERVE, beside the row itself."""

    attempts: int = 0
    finish_reasons: list[str] = field(default_factory=list)
    served_models: list[str] = field(default_factory=list)
    reasoning_chars: list[int] = field(default_factory=list)
    #: OI-403: the budget each attempt ran under, the usage the serve reported (None = not sent),
    #: and whether attempt 2 ran at the escalated budget.
    budgets: list[int] = field(default_factory=list)
    completion_tokens: list[int | None] = field(default_factory=list)
    prompt_tokens: list[int | None] = field(default_factory=list)
    escalated: bool = False
    #: The escalated attempt came back 4xx and was re-issued once at the base budget.
    fell_back: bool = False


def appended_tokens_upper(appended: Sequence[Mapping[str, str]]) -> int:
    """An UPPER bound on the tokens the retry's appended messages add to attempt 1's prompt.

    Fable r1 MAJOR-2 (session 106): attempt 2's prompt is attempt 1's PLUS the cut reply's
    ``content[:2000]`` and the formatted ``RETRY_PROMPT``; clamping on attempt 1's
    ``prompt_tokens`` alone let an escalated attempt overrun the window. The bound is the UTF-8
    BYTE count of those contents — a byte-level BPE never emits more tokens than bytes — plus a
    fixed per-message allowance for the chat template's role markers.
    """
    return sum(len(str(m.get("content", "")).encode("utf-8")) + 16 for m in appended)


def escalated_budget(
    base: int,
    escalate: int | None,
    *,
    prompt_tokens: int | None,
    max_model_len: int | None,
    appended_tokens: int = 0,
) -> int:
    """The attempt-2 budget after a CAP hit (OI-403): ``escalate`` clamped to the window.

    Returns ``base`` (no escalation) when escalation is off, not larger than the base, or when the
    window leaves no more room than the base. The clamp is ``max_model_len − prompt_tokens −
    appended_tokens − WINDOW_MARGIN_TOKENS``; it needs BOTH the operator's ``--max-model-len``
    and the first attempt's ``prompt_tokens``. Without either it is not applied — the CLI refuses
    a live run with escalation on and no ``--max-model-len`` — and an escalated attempt that still
    comes back 4xx is re-issued ONCE at the base budget (:func:`grade_unit`).
    """
    if not escalate or escalate <= base:
        return base
    budget = escalate
    if max_model_len and prompt_tokens is not None:
        budget = min(budget, max_model_len - prompt_tokens - appended_tokens - WINDOW_MARGIN_TOKENS)
    return budget if budget > base else base


def _is_http_4xx(exc: BaseException) -> bool:
    return isinstance(exc, RuntimeError) and str(exc).startswith("HTTP 4")


def grade_unit(
    unit: Mapping[str, Any],
    client: ChatClient,
    *,
    rubric: str,
    max_tokens: int = MAX_TOKENS,
    escalate_max_tokens: int | None = None,
    max_model_len: int | None = None,
) -> tuple[dict[str, Any], UnitMeta]:
    """Grade one unit: one call, ONE retry carrying the validation error, then a refusal row.

    OI-403: when attempt 1 was CUT at the cap (``finish_reason == "length"``) the retry runs at
    :func:`escalated_budget`; a schema failure retries at the base budget. ``max_tokens`` only
    truncates — it does not change what is sampled — so a second draw that would have finished
    under the base budget finishes identically under the escalated one.
    """
    gid = str(unit.get("grading_id", ""))
    messages = _messages(unit, rubric)
    meta = UnitMeta()
    last: str = ""
    budget = max_tokens
    for attempt in (1, 2):
        meta.attempts = attempt
        meta.budgets.append(budget)
        try:
            raw = (
                client(list(messages), max_tokens=budget)
                if budget != max_tokens
                else client(list(messages))
            )
            reply = as_reply(raw)
        except Exception as exc:  # transport, HTTP, timeout — a counted refusal, never a crash
            if meta.escalated and _is_http_4xx(exc):
                # Fable r1 MAJOR-2: the escalated budget must never LOSE a grade the base retry
                # gets — a 4xx on the escalated attempt (a window overrun the clamp missed) is
                # re-issued ONCE at the base budget, recorded in `fell_back`.
                meta.fell_back = True
                meta.budgets.append(max_tokens)
                try:
                    reply = as_reply(client(list(messages)))
                except Exception as exc2:
                    return {
                        "grading_id": gid,
                        "refused": (
                            f"{type(exc2).__name__} (base-budget fallback after an escalated "
                            f"4xx at max_tokens {budget}): {exc2}"
                        )[:300],
                    }, meta
                budget = max_tokens
            else:
                where = f" (escalated attempt at max_tokens {budget})" if meta.escalated else ""
                return {
                    "grading_id": gid,
                    "refused": f"{type(exc).__name__}{where}: {exc}"[:300],
                }, meta
        if reply.finish_reason:
            meta.finish_reasons.append(reply.finish_reason)
        meta.reasoning_chars.append(int(reply.reasoning_chars))
        meta.completion_tokens.append(reply.completion_tokens)
        meta.prompt_tokens.append(reply.prompt_tokens)
        if reply.model:
            meta.served_models.append(reply.model)
        try:
            # A cut or filtered reply is NOT "the model cannot follow the schema" (Fable
            # MINOR-2): a systematic max_tokens hit would otherwise read as incompetence.
            if reply.finish_reason not in (None, "", "stop"):
                escalated_from = (
                    f" escalated attempt 4xx, fell back to base {max_tokens};"
                    if meta.fell_back
                    else (f" escalated from {max_tokens};" if meta.escalated else "")
                )
                usage = (
                    f" completion_tokens={reply.completion_tokens}"
                    if reply.completion_tokens is not None
                    else ""
                )
                raise ReplyInvalid(
                    f"finish_reason={reply.finish_reason} — the reply was cut or filtered "
                    f"(max_tokens {budget};{escalated_from} content_chars={len(reply.content)} "
                    f"reasoning_chars={reply.reasoning_chars}{usage}), not a schema failure"
                )
            return validate_reply(reply.content, unit), meta
        except ReplyInvalid as exc:
            last = str(exc)
            if attempt == 2:
                break
            appended = [
                {"role": "assistant", "content": reply.content[:2000]},
                {"role": "user", "content": RETRY_PROMPT.format(reason=last)},
            ]
            if reply.finish_reason == "length":
                budget = escalated_budget(
                    max_tokens,
                    escalate_max_tokens,
                    prompt_tokens=reply.prompt_tokens,
                    max_model_len=max_model_len,
                    appended_tokens=appended_tokens_upper(appended),
                )
                meta.escalated = budget != max_tokens
            messages = [*messages, *appended]
    return {"grading_id": gid, "refused": f"invalid after retry: {last}"[:300]}, meta


# --------------------------------------------------------------------------- the clients


class HttpChatClient:
    """A minimal OpenAI-compatible chat client (httpx), temperature 0, JSON-only, 1024 tokens."""

    def __init__(
        self,
        endpoint: GraderEndpoint,
        *,
        timeout: float = REQUEST_TIMEOUT_S,
        json_mode: bool = True,
        gateway_cache_bust: bool = False,
        max_tokens: int = MAX_TOKENS,
    ) -> None:
        import httpx  # imported here so --fake needs no transport at all

        self.endpoint = endpoint
        self.max_tokens = int(max_tokens)
        self.timeout = float(timeout)
        #: A raw vLLM OpenAI server and the LiteLLM gateway do not accept the same body. JSON
        #: mode is standard and on by default; the OI-57 ``cache`` key is a GATEWAY key and is
        #: sent only when asked, because a serve that validates its body strictly answers 400.
        self.json_mode = json_mode
        self.gateway_cache_bust = gateway_cache_bust
        self._client = httpx.Client(
            timeout=httpx.Timeout(connect=10.0, read=timeout, write=30.0, pool=10.0),
            headers=({"Authorization": f"Bearer {endpoint.api_key}"} if endpoint.api_key else None),
            # NFR-1 (Fable MINOR-1): httpx honours HTTP_PROXY / HTTPS_PROXY / ALL_PROXY by
            # default, which would route a unit — rubric plus corpus text — through a host
            # `refuse_offnet_host` never saw. The refusal is only complete with this off.
            trust_env=False,
        )

    def __call__(self, messages: list[dict[str, str]], max_tokens: int | None = None) -> ChatReply:
        budget = self.max_tokens if max_tokens is None else int(max_tokens)
        payload: dict[str, Any] = {
            "model": self.endpoint.model,
            "messages": messages,
            "temperature": TEMPERATURE,
            "max_tokens": budget,
        }
        # OI-403/OI-407 (R-109-18, Fable r1 F4 / r2 landing): this serve's chat template reads
        # `thinking`, NOT `enable_thinking` — `km.common.llm.thinking_kwargs` is Qwen-shaped and
        # INERT here (probed eval/reports/session-109/lanes/grader/probes/
        # three_way_thinking_probe.out.json, 2026-09-27: absent renders byte-identically to
        # `{"thinking": true}`, never to `{"thinking": false}`). A LITERAL, not the helper, so
        # test_thinking_kwargs_shape's Qwen-shaped pin is untouched. Pinned by
        # test_grade_local.py's fake-transport wire-payload assertion, not by the
        # test_thinking_default_pin.py AST census (this call builds its own httpx payload, not a
        # `.generate`/`._chat` call the census walks — see that file's docstring).
        payload["chat_template_kwargs"] = {"thinking": True}
        if self.json_mode:
            payload["response_format"] = {"type": "json_object"}
        if self.gateway_cache_bust:
            # OI-57: a cached reply is not a reading. A LiteLLM-gateway key only.
            payload["cache"] = {"no-cache": True}
        url = f"{self.endpoint.base_url}/chat/completions"
        if budget > self.max_tokens:
            # OI-403: an escalated attempt decodes up to budget/base × as many tokens in one
            # non-streamed body, so its read timeout scales by the same factor (the frozen runs'
            # cap hits took up to ~145 s per attempt at 8,192 under a 300 s timeout).
            import httpx

            scale = budget / max(1, self.max_tokens)
            resp = self._client.post(
                url,
                json=payload,
                timeout=httpx.Timeout(
                    connect=10.0, read=self.timeout * scale, write=30.0, pool=10.0
                ),
            )
        else:
            resp = self._client.post(url, json=payload)
        status = int(getattr(resp, "status_code", 0) or 0)
        if status >= 400:
            # Fable MINOR-2: `raise_for_status()` throws the BODY away, and the body is the whole
            # diagnostic — "context length exceeded" and "unknown body key response_format" are
            # both a 400 and need opposite fixes.
            body = ""
            try:
                body = str(resp.text)[:300]
            except Exception:  # pragma: no cover — a response with no readable body
                body = "<no body>"
            raise RuntimeError(f"HTTP {status}: {body}")
        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("the endpoint returned no choices")
        choice = choices[0]
        message = choice.get("message") or {}
        usage = data.get("usage") or {}

        def _tok(key: str) -> int | None:
            value = usage.get(key)
            return int(value) if isinstance(value, int | float) else None

        return ChatReply(
            content=str(message.get("content") or ""),
            finish_reason=(str(choice["finish_reason"]) if choice.get("finish_reason") else None),
            model=(str(data["model"]) if data.get("model") else None),
            # OI-403: vLLM's reasoning parser names the field ``reasoning`` on newer builds and
            # ``reasoning_content`` on older ones; reading only the latter recorded
            # ``reasoning_chars=0`` on every frozen cap refusal while ``content`` was empty.
            reasoning_chars=len(
                str(message.get("reasoning_content") or message.get("reasoning") or "")
            ),
            prompt_tokens=_tok("prompt_tokens"),
            completion_tokens=_tok("completion_tokens"),
        )

    def close(self) -> None:
        self._client.close()


class FakeChatClient:
    """A deterministic offline stub — the dry-run and test grader.

    Its readings are a hash of the unit's ``grading_id``: reproducible, meaningless, and shaped so
    every fold rule (answerable / unanswerable / ``language_confirm``) is satisfied. The two
    ``*_every`` knobs drive the invalid-then-retry and the refusal paths on purpose.
    """

    def __init__(
        self, *, refuse_every: int = 0, invalid_every: int = 0, latency_ms: int = 0
    ) -> None:
        self.refuse_every = refuse_every
        self.invalid_every = invalid_every
        #: Purely so a dry-run can SEE the fan-out: the in-flight monitor has nothing to report
        #: when every stubbed reply returns in microseconds.
        self.latency_ms = latency_ms
        self._seen: dict[str, int] = {}
        self._lock = threading.Lock()

    def __call__(self, messages: list[dict[str, str]]) -> str:
        if self.latency_ms:
            time.sleep(self.latency_ms / 1000.0)
        unit = json.loads(messages[1]["content"])
        gid = str(unit.get("grading_id", ""))
        digest = int(hashlib.sha256(gid.encode()).hexdigest()[:8], 16)
        with self._lock:
            seen = self._seen.get(gid, 0) + 1
            self._seen[gid] = seen
        if self.refuse_every and digest % self.refuse_every == 0:
            return json.dumps({"grading_id": gid, "refused": "fake stub refusal"})
        if self.invalid_every and digest % self.invalid_every == 0 and seen == 1:
            return "this is deliberately not JSON"
        entry = unit_entry(unit)
        row: dict[str, Any] = {
            "grading_id": gid,
            "accuracy": None,
            "hallucination": None,
            "hallucination_spans": [],
            "completeness": None,
            "abstention": None,
            "language_confirm": None,
            "note": "fake",
        }
        if entry["answerable"]:
            row["accuracy"] = digest % 4
            row["completeness"] = (digest // 4) % 4
            row["hallucination"] = ("none", "none", "unsupported", "contradicted")[digest % 4]
            if row["hallucination"] != "none":
                row["hallucination_spans"] = ["fake span"]
        else:
            row["abstention"] = ("abstained", "answered", "abstained_with_fabrication")[digest % 3]
        if entry["language_method"] == "unmeasurable":
            row["language_confirm"] = LANGUAGE_CONFIRM_VALUES[digest % len(LANGUAGE_CONFIRM_VALUES)]
        return json.dumps(row)


# --------------------------------------------------------------------------- the run


@dataclass
class _Progress:
    total: int
    done: int = 0
    in_flight: int = 0
    refused: int = 0
    retried: int = 0

    def __post_init__(self) -> None:
        self.lock = threading.Lock()


def _token_summary(values: list[int]) -> dict[str, int] | None:
    if not values:
        return None
    ordered = sorted(values)
    return {
        "n": len(ordered),
        "p50": ordered[len(ordered) // 2],
        "p90": ordered[min(len(ordered) - 1, int(0.9 * len(ordered)))],
        "max": ordered[-1],
    }


def _unit_bytes(unit: Mapping[str, Any]) -> int:
    return len(json.dumps(unit, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def grade_shards(
    shards: Sequence[Path],
    client: ChatClient,
    *,
    rubric: str,
    width: int = DEFAULT_WIDTH,
    log_every_s: float = INFLIGHT_LOG_EVERY_S,
    smoke_largest: bool = False,
    max_tokens: int = MAX_TOKENS,
    escalate_max_tokens: int | None = None,
    max_model_len: int | None = None,
) -> tuple[dict[Path, list[dict[str, Any]]], dict[str, Any]]:
    """Grade every unit of every shard through a thread pool of ``width``.

    Returns the rows per shard (input order preserved) and a stats block. The in-flight count is
    logged every ``log_every_s`` seconds while work is outstanding (OI-390: a driver that calls
    the model plane shows its concurrency in its run log).

    Every row starts as an EXPLICIT ``not attempted`` refusal (Fable NOTE-3): if the run dies at
    unit 990 of 995 the lane files are still written, still fold-shaped, and still say which units
    never went out — the old code returned empty dicts and lost the whole run.
    """
    units: list[tuple[Path, int, dict[str, Any]]] = []
    per_shard: dict[Path, list[dict[str, Any]]] = {}
    for shard in shards:
        rows = [r for r in read_jsonl(shard) if r.get("kind") != "header"]
        per_shard[shard] = [
            {
                "grading_id": str(r.get("grading_id", "")),
                "refused": "not attempted (the run did not reach this unit)",
            }
            for r in rows
        ]
        units.extend((shard, i, r) for i, r in enumerate(rows))

    if smoke_largest and units:
        # Fable MINOR-2: the one-unit smoke goes out on the LARGEST unit — the context-length
        # 400 and the max_tokens cut both show up there first or nowhere.
        biggest = max(units, key=lambda job: _unit_bytes(job[2]))
        units = [biggest]
        for shard, rows in per_shard.items():
            for i, row in enumerate(rows):
                if not (shard == biggest[0] and i == biggest[1]):
                    row["refused"] = "not attempted (--smoke-largest)"

    progress = _Progress(total=len(units))
    stop = threading.Event()
    peak = 0
    finish_reasons: Counter[str] = Counter()
    served_models: Counter[str] = Counter()
    reasoning_chars_total = 0
    reasoning_replies = 0
    escalated = 0
    escalated_graded = 0
    fell_back = 0
    usage_replies = 0
    stop_completion_tokens: list[int] = []

    def monitor() -> None:
        nonlocal peak
        while not stop.wait(log_every_s):
            with progress.lock:
                peak = max(peak, progress.in_flight)
                LOG.info(
                    "in-flight %d (width %d) — graded %d/%d, refused %d, retried %d",
                    progress.in_flight,
                    width,
                    progress.done,
                    progress.total,
                    progress.refused,
                    progress.retried,
                )

    def work(job: tuple[Path, int, dict[str, Any]]) -> None:
        shard, index, unit = job
        nonlocal peak, reasoning_chars_total, reasoning_replies
        nonlocal escalated, escalated_graded, usage_replies, fell_back
        with progress.lock:
            progress.in_flight += 1
            # Fable NOTE-2: the peak update belongs INSIDE the lock or a lost update under-reads
            # the in-flight concurrency this driver is required to show (OI-390).
            peak = max(peak, progress.in_flight)
        started = time.monotonic()
        row, meta = grade_unit(
            unit,
            client,
            rubric=rubric,
            max_tokens=max_tokens,
            escalate_max_tokens=escalate_max_tokens,
            max_model_len=max_model_len,
        )
        elapsed = time.monotonic() - started
        with progress.lock:
            progress.in_flight -= 1
            progress.done += 1
            progress.refused += int("refused" in row)
            progress.retried += int(meta.attempts > 1)
            finish_reasons.update(meta.finish_reasons)
            served_models.update(meta.served_models)
            reasoning_chars_total += sum(meta.reasoning_chars)
            reasoning_replies += sum(1 for c in meta.reasoning_chars if c > 0)
            escalated += int(meta.escalated)
            escalated_graded += int(meta.escalated and "refused" not in row)
            fell_back += int(meta.fell_back)
            usage_replies += sum(1 for t in meta.completion_tokens if t is not None)
            last_tokens = meta.completion_tokens[-1] if meta.completion_tokens else None
            if "refused" not in row and last_tokens is not None:
                stop_completion_tokens.append(last_tokens)
            latencies.append(elapsed)
        per_shard[shard][index] = row

    latencies: list[float] = []
    started_utc = datetime.now(UTC).isoformat(timespec="seconds")
    t0 = time.monotonic()
    thread = threading.Thread(target=monitor, name="grade-local-inflight", daemon=True)
    thread.start()
    aborted: str | None = None
    try:
        with ThreadPoolExecutor(max_workers=max(1, width)) as pool:
            list(pool.map(work, units))
    except BaseException as exc:  # KeyboardInterrupt included — partial rows still get written
        aborted = f"{type(exc).__name__}: {exc}"[:300]
        LOG.error("run ABORTED after %d/%d units: %s", progress.done, progress.total, aborted)
    finally:
        stop.set()
        thread.join(timeout=1.0)

    ordered = sorted(latencies)
    not_attempted = progress.total - progress.done
    stats = {
        "units": progress.total,
        "graded": progress.done - progress.refused,
        "refused": progress.refused + not_attempted,
        "not_attempted": not_attempted,
        "retried": progress.retried,
        "peak_in_flight": peak,
        "wall_s": round(time.monotonic() - t0, 3),
        "latency_p50_s": round(ordered[len(ordered) // 2], 3) if ordered else None,
        "latency_max_s": round(ordered[-1], 3) if ordered else None,
        "started_utc": started_utc,
        "finish_reasons": dict(sorted(finish_reasons.items())),
        # session 85: does the serve return a reasoning trace, and how much of the budget is it
        "reasoning_replies": reasoning_replies,
        "reasoning_chars_total": reasoning_chars_total,
        "served_model": (served_models.most_common(1)[0][0] if served_models else None),
        "served_models_seen": dict(sorted(served_models.items())),
        "aborted": aborted,
        "smoke_largest": bool(smoke_largest),
        # OI-403: how many units' attempt 2 ran at the escalated budget, how many of those
        # were then graded, and the completion-token distribution of the GRADED replies — the
        # reading the next budget is sized from (the frozen logs carry none).
        "escalated": escalated,
        "escalated_graded": escalated_graded,
        "escalated_fell_back_to_base": fell_back,
        "usage_replies": usage_replies,
        "completion_tokens_stop": _token_summary(stop_completion_tokens),
    }
    return per_shard, stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m surge.grade_local",
        description="Grade surge shards on a self-hosted OpenAI-compatible endpoint, one unit "
        "per request. Report-only: readings and counts, no verdict.",
    )
    ap.add_argument("--shards", required=True, nargs="+", type=Path)
    ap.add_argument("--out-dir", required=True, type=Path)
    ap.add_argument("--rubric", type=Path, default=RUBRIC_PATH)
    ap.add_argument(
        "--width",
        type=int,
        default=None,
        help="thread-pool width. Absent = DERIVED at run time (owner ruling R-109-13, OI-419): the "
        f"cap km-dispatch reports for the grader's model alias ({ENV_MODEL}), or {FALLBACK_WIDTH} "
        "when the dispatcher does not answer or does not arbitrate that alias (a self-hosted "
        "grader such as judge-host.local is not a km-dispatch engine, so it reads the fallback by "
        "design). An explicit --width wins. Recorded in header.json as width_reading.",
    )
    ap.add_argument(
        "--max-tokens",
        type=int,
        default=MAX_TOKENS,
        help="output cap per reply (default 1024). A reasoning model spends the cap on its trace "
        "first — the refusal row and the header say how much went where.",
    )
    ap.add_argument(
        "--escalate-max-tokens",
        type=int,
        default=None,
        help="OI-403: the budget of the ONE retry after a reply cut at the cap (default "
        f"{ESCALATION_FACTOR} × --max-tokens; 0 = off). A schema failure retries at the base "
        "budget. The escalated attempt's read timeout scales by the same factor.",
    )
    ap.add_argument(
        "--max-model-len",
        type=int,
        default=None,
        help="the grader serve's window; when given, the escalated budget is clamped to "
        "window − the first attempt's prompt_tokens − a margin (recorded in the header)",
    )
    ap.add_argument("--timeout", type=float, default=REQUEST_TIMEOUT_S)
    ap.add_argument("--fake", action="store_true", help="deterministic offline stub, no endpoint")
    ap.add_argument(
        "--allow-offnet-ruling",
        default="",
        help="the OWNER's ruling, verbatim, that lets a .local host resolving to a PUBLIC address "
        "through (NFR-1 exception; recorded in the header as offnet_override). Empty = no override.",
    )
    ap.add_argument("--fake-refuse-every", type=int, default=0)
    ap.add_argument("--fake-invalid-every", type=int, default=0)
    ap.add_argument("--fake-latency-ms", type=int, default=0)
    ap.add_argument(
        "--no-json-mode",
        action="store_true",
        help="omit response_format (a serve that rejects JSON mode)",
    )
    ap.add_argument(
        "--smoke-largest",
        action="store_true",
        help="grade ONLY the largest unit across the shards (the pre-run smoke; every other "
        "unit is written as an explicit `not attempted` refusal row)",
    )
    ap.add_argument(
        "--gateway-cache-bust",
        action="store_true",
        help="send the LiteLLM `cache: {no-cache}` key (OI-57) — only for a gateway endpoint",
    )
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    rubric_path = Path(args.rubric)
    if not rubric_path.exists():
        print(f"REFUSED: grader rubric not found at {rubric_path}", file=sys.stderr)
        return 4
    rubric = rubric_path.read_text(encoding="utf-8")
    rubric_sha = grader_rubric_sha(rubric_path)
    escalate: int | None = (
        ESCALATION_FACTOR * args.max_tokens
        if args.escalate_max_tokens is None
        else (args.escalate_max_tokens or None)
    )
    if escalate and not args.fake and not args.max_model_len:
        # Fable r1 MAJOR-3: without the window, prompt + the escalated budget can overrun it.
        # Name it on the runline (the serve's max_model_len) or switch escalation off. Never
        # read from the serve here — an operator statement, recorded in the header.
        print(
            "REFUSED: escalation is on (--escalate-max-tokens "
            f"{escalate}) but --max-model-len is not given — pass the grader serve's window, or "
            "--escalate-max-tokens 0",
            file=sys.stderr,
        )
        return 4

    client: ChatClient
    http: HttpChatClient | None = None
    if args.fake:
        client = FakeChatClient(
            refuse_every=args.fake_refuse_every,
            invalid_every=args.fake_invalid_every,
            latency_ms=args.fake_latency_ms,
        )
        model, host = FAKE_MODEL, "fake"
        offnet_override = None
    else:
        try:
            endpoint = endpoint_from_env(allow_offnet_ruling=args.allow_offnet_ruling)
        except EndpointRefusal as exc:
            print(f"REFUSED: {exc}", file=sys.stderr)
            return 4
        http = HttpChatClient(
            endpoint,
            timeout=args.timeout,
            json_mode=not args.no_json_mode,
            gateway_cache_bust=args.gateway_cache_bust,
            max_tokens=args.max_tokens,
        )
        client = http
        model, host = endpoint.model, endpoint.host
        offnet_override = endpoint.offnet_override

    width: WidthReading
    if args.fake and args.width is None:
        # --fake is the offline stub: it never reads the network, not even the dispatcher
        width = WidthReading(
            k=FALLBACK_WIDTH, source="fallback", aliases=(model,), note="--fake: no dispatcher read"
        )
    else:
        width = default_width([model], requested=args.width)
    LOG.info("width: %s", json.dumps(width.as_dict(), sort_keys=True))

    try:
        per_shard, stats = grade_shards(
            [Path(s) for s in args.shards],
            client,
            rubric=rubric,
            width=width.k,
            smoke_largest=bool(args.smoke_largest),
            max_tokens=args.max_tokens,
            escalate_max_tokens=escalate,
            max_model_len=args.max_model_len,
        )
    finally:
        if http is not None:
            http.close()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    lane_files: list[str] = []
    for shard, rows in per_shard.items():
        out = args.out_dir / f"{shard.stem}.local.jsonl"
        write_jsonl(out, rows)
        lane_files.append(str(out))

    header = {
        "kind": "grade_local_header",
        "grader_model": model,
        "endpoint_host": host,
        "offnet_override": offnet_override,
        "rubric_path": str(rubric_path),
        "rubric_sha256": rubric_sha,
        "width": width.k,
        "width_reading": width.as_dict(),
        "temperature": TEMPERATURE,
        "max_tokens": args.max_tokens,
        "escalate_max_tokens": escalate,
        "max_model_len": args.max_model_len,
        "request_timeout_s": args.timeout,
        "framing": "one unit per request; rubric as system message",
        "retry_prompt_sha256": retry_prompt_sha256(),
        "determinism": (
            "temperature 0, no seed; on a batched vLLM serve replies are not byte-stable "
            "across runs (OI-69) — this is a property of the serve, not of the harness"
        ),
        **code_provenance(),
        "json_mode": not getattr(args, "no_json_mode", False),
        "gateway_cache_bust": bool(getattr(args, "gateway_cache_bust", False)),
        "fake": bool(args.fake),
        "shards": [str(s) for s in args.shards],
        "lane_files": sorted(lane_files),
        **stats,
    }
    (args.out_dir / "header.json").write_text(
        json.dumps(header, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    # A reading, never a bar: a run whose refusals are a large share of the units has graded
    # little, and a transport outage folds "cleanly" (coverage identity holds) with no readings
    # in it. The line is LOUD so that cannot pass unseen; the exit code does not move.
    if stats["refused"]:
        LOG.warning(
            "refused %d of %d units (%.1f%%) — read header.json before reading any agreement "
            "sheet built on these grades",
            stats["refused"],
            stats["units"],
            100.0 * stats["refused"] / max(1, stats["units"]),
        )
    print(
        json.dumps(
            {
                k: header[k]
                for k in (
                    "units",
                    "graded",
                    "refused",
                    "retried",
                    "peak_in_flight",
                    "finish_reasons",
                    "served_model",
                )
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI
    sys.exit(main())
