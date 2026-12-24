"""The judge SEAM of construct (1): a protocol, the stub the tests use, and the gateway adapter.

Owner ruling R-141-19: the judge is a strong LOCAL model chosen for this activity; km-verify is reserved. Which local
alias is the owner's pick (plan Q13: km-generate with thinking stated, d3 read beside it), so the adapter takes the
alias and the thinking flag as REQUIRED arguments — there is no default judge and no default thinking state.

Every judgement is one chat call: the template's system and user messages, temperature 0, the LiteLLM cache busted,
``enable_thinking`` stated through :func:`km.common.llm.thinking_kwargs` (never left to the serve's default: an absent
flag means thinking ON and an empty answer at a small budget). The reply must be ``{"grade": 0|1|2|3}``; one repair
turn on anything else, then the judgement FAILS CLOSED (``ok=False``): a failed judgement is counted by the scorer and
never becomes a grade.

No test calls :class:`GatewayJudge` against a model. Its request body is pinned by a fake client in
``tests/unit/eval_tools/ctxrel/test_gateway_judge.py`` and its call site is registered in
``tests/unit/test_thinking_default_pin.py``.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Protocol

GRADES = (0, 1, 2, 3)

REPAIR_NOTE = 'Your reply was not the required JSON object. Reply with ONLY {"grade": N} where N is 0, 1, 2 or 3.'


class GradeParseError(ValueError):
    """The judge's reply is not ``{"grade": 0|1|2|3}``."""


@dataclass(frozen=True)
class GradeRequest:
    """One judgement to make: one view under one template."""

    view_id: str
    template_id: str
    template_sha: str
    messages: tuple[Mapping[str, str], ...]


@dataclass(frozen=True)
class GradeResult:
    view_id: str
    template_id: str
    ok: bool
    grade: int | None
    error: str | None = None
    repaired: bool = False


class Judge(Protocol):
    """A grader of blind views. ``identity`` is the ENGINE-reported identity (never the alias alone); ``grade`` never
    raises for a model or transport failure — the result carries ``ok=False``."""

    def identity(self) -> str: ...

    def grade(self, requests: Sequence[GradeRequest]) -> list[GradeResult]: ...


def _json_span(reply: str) -> str:
    s = reply.strip()
    if s.startswith("```"):
        s = s.strip("`")
        s = s[4:] if s.lower().startswith("json") else s
    a, b = s.find("{"), s.rfind("}")
    return s[a : b + 1] if 0 <= a < b else s


def parse_grade(reply: str) -> int:
    """The grade of a reply, or :class:`GradeParseError`. Strict: an integer 0-3 under the key ``grade`` (a bool, a
    float, a string digit or a bare number is refused — the contract is the JSON object)."""
    try:
        obj = json.loads(_json_span(reply or ""))
    except ValueError as exc:
        raise GradeParseError("not JSON") from exc
    if not isinstance(obj, dict) or "grade" not in obj:
        raise GradeParseError("no grade key")
    g = obj["grade"]
    if isinstance(g, bool) or not isinstance(g, int) or g not in GRADES:
        raise GradeParseError("grade is not an integer 0-3")
    return g


def grade_one(ask: Callable[[list[dict[str, str]]], str], request: GradeRequest) -> GradeResult:
    """One judgement through ``ask`` (messages -> reply text): the answer, then at most ONE repair turn. A raised
    ``Exception`` (transport, empty answer, timeout) is a failed judgement, never a crash and never a grade."""
    messages = [dict(m) for m in request.messages]
    error = ""
    for attempt in range(2):
        try:
            reply = ask(messages)
        except Exception as exc:  # noqa: BLE001 — a judge failure is recorded, the run goes on
            return GradeResult(
                request.view_id, request.template_id, False, None, type(exc).__name__, attempt > 0
            )
        try:
            return GradeResult(
                request.view_id, request.template_id, True, parse_grade(reply), None, attempt > 0
            )
        except GradeParseError as exc:
            error = f"unparseable reply: {exc}"
            messages = [
                *messages,
                {"role": "assistant", "content": reply},
                {"role": "user", "content": REPAIR_NOTE},
            ]
    return GradeResult(request.view_id, request.template_id, False, None, error, True)


class StubJudge:
    """The test judge. ``reply(request, attempt)`` returns a grade (int) or raw reply text; attempt 0 is the answer,
    attempt 1 the repair turn. ``calls`` counts judgements started (not attempts)."""

    def __init__(
        self,
        reply: Callable[[GradeRequest, int], int | str],
        *,
        judge_id: str = "stub-judge",
    ) -> None:
        self._reply = reply
        self._judge_id = judge_id
        self.calls = 0

    def identity(self) -> str:
        return self._judge_id

    def grade(self, requests: Sequence[GradeRequest]) -> list[GradeResult]:
        out: list[GradeResult] = []
        for req in requests:
            self.calls += 1
            attempt = {"n": 0}

            def ask(
                messages: list[dict[str, str]], req: GradeRequest = req, attempt: dict = attempt
            ) -> str:
                r = self._reply(req, attempt["n"])
                attempt["n"] += 1
                return (
                    json.dumps({"grade": r})
                    if isinstance(r, int) and not isinstance(r, bool)
                    else str(r)
                )

            out.append(grade_one(ask, req))
        return out


class JudgeConfigError(ValueError):
    pass


class GatewayJudge:
    """The LOCAL judge through the LiteLLM gateway (``km.common.llm.LLMClient``).

    ``model`` is a LiteLLM stable name the owner picked for this activity (never ``km-verify``: R-141-19 reserves it;
    refused here). ``enable_thinking`` is REQUIRED and goes on the wire on every call. ``width`` is the fan-out: set it
    to the judge engine's dispatcher cap (a serial driver on a live engine is a defect). ``identity_reader`` returns the
    ENGINE-reported identity string; an empty identity refuses the run (``ctxrel.run``).
    """

    RESERVED = frozenset({"km-verify"})
    #: the circularity of the card: the reranker never grades its own output (and is not a chat alias)
    NEVER_A_JUDGE = frozenset({"km-rerank"})

    def __init__(
        self,
        llm: Any,
        *,
        model: str,
        enable_thinking: bool,
        identity_reader: Callable[[], str],
        max_tokens: int,
        width: int,
        read_timeout_s: float | None = None,
    ) -> None:
        if model in self.RESERVED:
            raise JudgeConfigError(
                f"{model} is reserved (R-141-19): this judge is a local alias, or the owner waives it by ruling"
            )
        if model in self.NEVER_A_JUDGE:
            raise JudgeConfigError(
                f"{model} cannot judge retrieval output: the reranker never grades itself"
            )
        if not isinstance(enable_thinking, bool):
            raise JudgeConfigError("enable_thinking must be stated as True or False")
        if width < 1 or max_tokens < 1:
            raise JudgeConfigError("width and max_tokens must be >= 1")
        self._llm = llm
        self.model = model
        self.enable_thinking = enable_thinking
        self._identity_reader = identity_reader
        self.max_tokens = max_tokens
        self.width = width
        self.read_timeout_s = read_timeout_s

    def identity(self) -> str:
        ident = self._identity_reader()
        if not ident:
            return ""
        return f"{self.model}|thinking={'on' if self.enable_thinking else 'off'}|{ident}"

    def _ask(self, messages: list[dict[str, str]]) -> str:
        from km.common.llm import thinking_kwargs

        return self._llm.generate(
            messages,
            model=self.model,
            max_tokens=self.max_tokens,
            temperature=0.0,
            extra_body={"cache": {"no-cache": True}, **thinking_kwargs(self.enable_thinking)},
            read_timeout_s=self.read_timeout_s,
        )

    def grade(self, requests: Sequence[GradeRequest]) -> list[GradeResult]:
        if not requests:
            return []
        with ThreadPoolExecutor(max_workers=self.width) as pool:
            return list(pool.map(lambda r: grade_one(self._ask, r), requests))


def serving_identity(
    alias: str, base_url: str | None, api_key: str | None
) -> str:  # pragma: no cover - live
    """The engine-reported identity of the serve behind ``alias`` (``km.common.serving.engine_serve_identity``, read
    fresh): root, served id, vLLM version and window. Empty when the root cannot be read — an alias is never its own
    identity (CLAUDE.md recurring mistake 5)."""
    from km.common import serving

    rec = serving.engine_serve_identity(alias, base_url=base_url, api_key=api_key)
    if not rec or not rec.get("root"):
        return ""
    return "|".join(
        f"{k}={rec.get(k)}" for k in ("root", "served_id", "vllm_version", "max_model_len")
    )
