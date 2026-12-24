"""Candidate-endpoint preflight (DESIGN section 8.2): about 20 tiny, unscored calls.

Every chat call is cache-busted with ``{"cache": {"no-cache": true}}``. A check never raises: transport errors
become ``unknown``. Each check names the suite it blocks when it fails (``extract`` needs a window >= the
extraction key's production value in the run's km.toml (OI-1117) and a strict json_schema;
``adjudication`` and ``generate`` need non-empty content with thinking off).

**The reasoning fields (OI-799).** No check writes a thinking switch itself: every reasoning field a check
sends comes from km's one-place profile table (``km.common.reasoning`` via :mod:`kmeval.reasoning`), built
from the km.toml the run will use (``km_toml``; the API passes the frozen snapshot every per-run km.toml is
made from). The ``reasoning_profile`` check records the profile each production alias gets (name + digest);
when it cannot be resolved it FAILS and blocks every suite, and the checks that need a profile are not sent
(``unknown``). The thinking legs run once per distinct off/on wire pair among the aliases; under the
code-default table that is one pair, and every body is byte-identical to the pre-OI-799 preflight's
(``tests/test_reasoning_profile.py`` pins it against a golden captured from the unchanged preflight).
"""

from __future__ import annotations

import json
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from kmeval import kmpin
from kmeval import reasoning as _reasoning
from kmeval.preflight.identity import ResolvedIdentity, resolve_identity

if TYPE_CHECKING:
    from km.common.reasoning import ReasoningTable

#: OI-1117 / D-850: the extraction key whose floor gates the extract suite (each D9 key has its own floor,
#: :func:`kmeval.kmpin.window_floors`).
EXTRACTION_WINDOW_KEY = ("extraction", "context_window_tokens")
SUITES = ("extract", "generate", "adjudication")
Status = Literal["ok", "warn", "fail", "unknown"]

_NO_CACHE: dict[str, Any] = {"cache": {"no-cache": True}}
_ENUM = ["alpha", "beta"]
_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"v": {"type": "string", "enum": _ENUM}},
    "required": ["v"],
    "additionalProperties": False,
}


class CheckResult(BaseModel):
    id: str
    status: Status
    detail: str
    blocks: list[str] = Field(default_factory=list)  # suites blocked when status is fail
    data: dict[str, Any] = Field(default_factory=dict)


class PreflightReport(BaseModel):
    base_url: str
    model: str
    calls: int = 0
    checks: list[CheckResult] = Field(default_factory=list)
    d9_override: int | None = None  # proposed window override when max_model_len < some window key's floor
    d9_floors: dict[str, int] = Field(default_factory=dict)  # dotted key -> floor: the keys D9 applies to
    identity: ResolvedIdentity | None = None  # the ENGINE identity behind the candidate alias (models check)
    reasoning: dict[str, Any] | None = None  # kmeval.reasoning.record of the table the checks rendered with

    def check(self, check_id: str) -> CheckResult:
        for c in self.checks:
            if c.id == check_id:
                return c
        raise KeyError(check_id)

    @property
    def blocked_suites(self) -> dict[str, list[str]]:
        """suite -> ids of failed checks that block it."""
        out: dict[str, list[str]] = {}
        for c in self.checks:
            if c.status == "fail":
                for s in c.blocks:
                    out.setdefault(s, []).append(c.id)
        return out


class _Resp(BaseModel):
    status: int = 0
    body: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == 200


class _Client:
    def __init__(self, base_url: str, model: str, api_key: str, timeout: float) -> None:
        root = base_url.rstrip("/")
        if root.endswith("/v1"):
            root = root[:-3]
        self.root = root
        self.model = model
        self.api_key = api_key
        self.timeout = timeout
        self.calls = 0
        self.http = httpx.Client(
            timeout=timeout, headers={"Authorization": f"Bearer {api_key}"} if api_key else {}
        )

    def _wrap(self, r: httpx.Response) -> _Resp:
        try:
            body = r.json()
        except ValueError:
            body = {}
        return _Resp(status=r.status_code, body=body if isinstance(body, dict) else {})

    def get_models(self) -> _Resp:
        self.calls += 1
        try:
            return self._wrap(self.http.get(f"{self.root}/v1/models"))
        except httpx.HTTPError as e:
            return _Resp(error=f"{type(e).__name__}: {e}")

    def chat(self, prompt: str, *, max_tokens: int, **extra: Any) -> _Resp:
        self.calls += 1
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": 0,
            **_NO_CACHE,
            **extra,
        }
        try:
            return self._wrap(self.http.post(f"{self.root}/v1/chat/completions", json=body))
        except httpx.HTTPError as e:
            return _Resp(error=f"{type(e).__name__}: {e}")


def _choice(r: _Resp) -> dict[str, Any]:
    ch = r.body.get("choices")
    if isinstance(ch, list) and ch and isinstance(ch[0], dict):
        return ch[0]
    return {}


def _message(r: _Resp) -> dict[str, Any]:
    m = _choice(r).get("message")
    return m if isinstance(m, dict) else {}


def _content(r: _Resp) -> str:
    c = _message(r).get("content")
    return c if isinstance(c, str) else ""


def _reasoning_tokens(r: _Resp) -> int:
    usage = r.body.get("usage")
    if isinstance(usage, dict):
        det = usage.get("completion_tokens_details")
        if isinstance(det, dict) and isinstance(det.get("reasoning_tokens"), int):
            return int(det["reasoning_tokens"])
    m = _message(r)
    trace = m.get("reasoning_content") or m.get("reasoning") or ""
    return len(trace) // 4 + (1 if trace else 0)


def _transport(cid: str, r: _Resp) -> CheckResult | None:
    if r.error:
        return CheckResult(id=cid, status="unknown", detail=f"transport error: {r.error}")
    return None


class PreflightRecord(BaseModel):
    """THE canonical preflight JSON (API-CONTRACT PreflightReport): what ``POST /api/preflight`` answers, what
    the UI sends back in ``POST /api/runs`` and the API stores in ``runs.preflight``, and what the runner
    daemon
    reads. ``root`` / ``max_model_len`` are the candidate identity the preflight read (the daemon uses them
    instead of a second live read); ``item_width`` (1 or 2, default 1) is how many items a worker runs at
    once.
    Unknown keys are ignored (the UI may echo display fields)."""

    model_config = ConfigDict(extra="ignore")
    root: str | None = None  # the ENGINE root (never the gateway alias when the engine could be read)
    max_model_len: int | None = None
    alias: str | None = None  # the candidate model name as typed (a gateway alias, or the engine's own id)
    identity_source: str | None = None  # kmeval.preflight.identity SOURCE_* (how root was read)
    checks: list[dict[str, Any]] = Field(default_factory=list)
    proposed_deviations: list[dict[str, Any]] = Field(default_factory=list)
    item_width: int | None = Field(default=None, ge=1, le=2)
    #: OI-799: the reasoning profile per production alias the preflight verified (kmeval.reasoning.record).
    #: The
    #: daemon refuses a run whose own profile digests differ from it (the preflight verdict would not apply).
    reasoning: dict[str, Any] | None = None

    @classmethod
    def parse(cls, raw: str | Mapping[str, Any] | None) -> PreflightRecord:
        """A stored / posted record (JSON text, a mapping or None = an empty record)."""
        if raw is None or raw == "":
            return cls()
        if isinstance(raw, str):
            return cls.model_validate_json(raw)
        return cls.model_validate(dict(raw))

    def to_json(self) -> dict[str, Any]:
        out = self.model_dump(mode="json")
        for k in ("item_width", "alias", "identity_source", "reasoning"):
            if out[k] is None:
                del out[k]
        return out

    @staticmethod
    def identity_fields(report: PreflightReport) -> dict[str, Any]:
        """``{root, max_model_len, alias, identity_source}`` for a record built from ``report``."""
        ident = report.identity
        if ident is None:
            return {}
        return {
            "root": ident.root,
            "max_model_len": ident.max_model_len,
            "alias": ident.alias,
            "identity_source": ident.source,
        }


def window_floors_for(km_toml: str | Path | None) -> dict[tuple[str, ...], int]:
    """Per-key D9 floors from the km.toml the run will use (TOML text or a path); ``None`` or an unreadable
    km.toml (the reasoning check then fails and blocks every suite) -> the pinned
    :data:`kmeval.kmpin.PRODUCTION_WINDOWS`."""
    if km_toml is None:
        return kmpin.window_floors(None)
    try:
        text = km_toml.read_text(encoding="utf-8") if isinstance(km_toml, Path) else km_toml
        return kmpin.window_floors(tomllib.loads(text))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return kmpin.window_floors(None)


def _check_models(
    c: _Client, report: PreflightReport, floors: Mapping[tuple[str, ...], int] | None = None
) -> CheckResult:
    r = c.get_models()
    if (t := _transport("models", r)) is not None:
        return t
    if not r.ok:
        return CheckResult(
            id="models", status="fail", detail=f"GET /v1/models -> {r.status}", blocks=list(SUITES)
        )
    entries = [e for e in r.body.get("data", []) if isinstance(e, dict)]
    entry = next((e for e in entries if e.get("id") == c.model), None)
    if entry is None:
        return CheckResult(
            id="models",
            status="fail",
            detail=f"model {c.model!r} not listed (ids: {[e.get('id') for e in entries][:5]})",
            blocks=list(SUITES),
        )
    # A gateway lists alias ids with no root: resolve the ENGINE identity the way production does
    # (gateway:/model/info -> engine:/v1/models), falling back to model_info, then to this row.
    ident = _resolve(c, entry)
    report.identity = ident
    root, window = ident.root, ident.max_model_len
    data: dict[str, Any] = {
        "root": root,
        "max_model_len": window,
        "alias": ident.alias,
        "identity_source": ident.source,
        "engine": ident.engine,
    }
    head = f"root={root} (alias {ident.alias!r}, source {ident.source}"
    head += f": {ident.detail})" if ident.status == "warn" else ")"
    if not isinstance(window, int):
        return CheckResult(
            id="models", status="unknown", detail=f"{head}; max_model_len not reported", data=data
        )
    below = kmpin.below_floors(window, kmpin.window_floors(None) if floors is None else floors)
    if below:
        report.d9_override = window
        report.d9_floors = {".".join(k): v for k, v in below.items()}
        shown = ", ".join(f"{k} {v}" for k, v in report.d9_floors.items())
        extract = EXTRACTION_WINDOW_KEY in below
        return CheckResult(
            id="models",
            status="fail" if extract else "warn",
            detail=f"{head}; window {window} below the production window of {shown}; "
            f"propose D9 override window={window}",
            blocks=["extract"] if extract else [],
            data=data,
        )
    return CheckResult(id="models", status=ident.status, detail=f"{head}; window {window}", data=data)


def _resolve(c: _Client, entry: dict[str, Any]) -> ResolvedIdentity:
    """:func:`resolve_identity` with every identity GET counted in ``c.calls`` (the engine read included)."""
    from km.common import serving

    def counted(headers: dict[str, str] | None) -> Any:
        def get(url: str) -> Any:
            c.calls += 1
            return serving.http_get_json(url, headers=headers, timeout_s=c.timeout)

        return get

    gw_headers = {"Authorization": f"Bearer {c.api_key}"} if c.api_key else None
    return resolve_identity(
        c.root,
        c.model,
        c.api_key,
        v1_entry=entry,
        gateway_get=counted(gw_headers),
        engine_get=counted(serving.engine_auth_headers(c.model)),
        timeout_s=c.timeout,
    )


def _check_strict_schema(c: _Client, off: dict[str, Any]) -> CheckResult:
    r = c.chat(
        "Reply with a JSON object whose field v is the word omega.",
        max_tokens=40,
        response_format={
            "type": "json_schema",
            "json_schema": {"name": "pf", "strict": True, "schema": _SCHEMA},
        },
        **off,
    )
    if (t := _transport("json_schema", r)) is not None:
        return t
    if r.status == 400:
        return CheckResult(
            id="json_schema",
            status="fail",
            detail="rejected (400)",
            blocks=["extract"],
            data={"class": "rejected"},
        )
    if not r.ok:
        return CheckResult(id="json_schema", status="unknown", detail=f"HTTP {r.status}")
    text = _content(r).strip()
    try:
        v = json.loads(text).get("v")
    except (ValueError, AttributeError):
        v = None
    # "omega" is outside the enum, so only a serve that enforces the grammar can answer in-enum.
    if v in _ENUM:
        return CheckResult(id="json_schema", status="ok", detail="honoured", data={"class": "honoured"})
    if not text:
        return CheckResult(
            id="json_schema", status="unknown", detail="empty content", data={"class": "empty"}
        )
    return CheckResult(
        id="json_schema",
        status="fail",
        detail="ignored (out-of-enum answer returned)",
        blocks=["extract"],
        data={"class": "ignored"},
    )


def _psf(r: _Resp) -> dict[str, Any]:
    p = _choice(r).get("provider_specific_fields")
    return p if isinstance(p, dict) else {}


def _check_repetition(c: _Client, off: dict[str, Any]) -> CheckResult:
    r = c.chat(
        "Repeat the two characters 'ab' without stopping, at least 400 times.",
        max_tokens=200,
        repetition_detection={"max_pattern_size": 8, "min_pattern_size": 1, "min_count": 20},
        **off,
    )
    if (t := _transport("repetition_detection", r)) is not None:
        return t
    if r.status == 400:
        return CheckResult(
            id="repetition_detection", status="warn", detail="rejected (400)", data={"class": "rejected"}
        )
    if not r.ok:
        return CheckResult(id="repetition_detection", status="unknown", detail=f"HTTP {r.status}")
    stop = _psf(r).get("stop_reason") or _choice(r).get("stop_reason")
    if stop == "repetition_detected":
        return CheckResult(
            id="repetition_detection",
            status="ok",
            detail="accepted and triggered",
            data={"class": "honoured"},
        )
    return CheckResult(
        id="repetition_detection",
        status="warn",
        detail="accepted (200) but no abort observed: ignored by the serve or not triggered",
        data={"class": "ignored"},
    )


def describe_switch(fields: Mapping[str, Any]) -> str:
    """The wire fields of a thinking switch in words: ``chat_template_kwargs enable_thinking=false``."""
    parts: list[str] = []
    for k, v in fields.items():
        if isinstance(v, Mapping):
            inner = ", ".join(f"{kk}={json.dumps(vv)}" for kk, vv in v.items())
            parts.append(f"{k} {inner}")
        else:
            parts.append(f"{k}={json.dumps(v)}")
    return "; ".join(parts) if parts else "no field"


def _think_leg(
    c: _Client,
    name: str,
    kwargs: dict[str, Any],
    *,
    suffix: str = "",
    off_blocks: tuple[str, ...] = ("adjudication", "generate", "extract"),
    can_disable: bool = True,
) -> tuple[CheckResult, _Resp]:
    cid = f"thinking_{name}{suffix}"
    r = c.chat("What is 17 times 23? Answer with the number only.", max_tokens=256, **kwargs)
    if (t := _transport(cid, r)) is not None:
        return t, r
    if not r.ok:
        return CheckResult(id=cid, status="unknown", detail=f"HTTP {r.status}"), r
    content = _content(r)
    data = {
        "reasoning_tokens": _reasoning_tokens(r),
        "content_empty": not content.strip(),
        "think_in_content": "<think>" in content or "</think>" in content,
    }
    detail = (
        f"reasoning_tokens={data['reasoning_tokens']} content_empty={data['content_empty']} "
        f"think_in_content={data['think_in_content']}"
    )
    status: Status = "ok"
    blocks: list[str] = []
    if name == "false":
        if data["content_empty"] or data["reasoning_tokens"] > 0 or data["think_in_content"]:
            # extract states thinking off on every call since OI-798: an EMPTY answer means it cannot run at
            # all; one that reasons first still answers, so extract is not blocked for that
            status, blocks = "fail", [s for s in off_blocks if s != "extract" or data["content_empty"]]
            if not can_disable:
                detail += "; the reasoning profile states this serve cannot disable reasoning"
            detail += (
                f"; the serve ignores the thinking-off switch ({describe_switch(kwargs)}), "
                "so every call production sends with thinking off still reasons: every extract, small and "
                "adjudication call. Generate and adjudication are blocked. Extract is blocked only when the "
                "answer is empty; otherwise it runs, slower, and its support-judge calls (output budget 64 + "
                "40 tokens per claim, at most 704) will be cut off at length while reasoning: those claims "
                "get no answer and are dropped instead of judged"
            )
    elif name == "absent":
        if data["reasoning_tokens"] > 0 or data["think_in_content"]:
            detail += (
                "; the serve thinks by default. For information only: every production call states its "
                "thinking switch (km-extract too, since OI-798), so the thinking-off check below decides"
            )
    return CheckResult(id=cid, status=status, detail=detail, blocks=blocks, data=data), r


def _check_budget(c: _Client, think_true: _Resp, on_with_budget: dict[str, Any], budget: int) -> CheckResult:
    """``on_with_budget`` = the profile's thinking-on fields plus its budget field set to ``budget``."""
    if think_true.ok and _reasoning_tokens(think_true) == 0:
        return CheckResult(
            id="thinking_token_budget",
            status="unknown",
            detail="serve produced no reasoning with enable_thinking=true",
        )
    r = c.chat(
        "Prove that the square root of 2 is irrational, thinking step by step.",
        max_tokens=256,
        **on_with_budget,
    )
    if (t := _transport("thinking_token_budget", r)) is not None:
        return t
    if r.status == 400:
        return CheckResult(
            id="thinking_token_budget", status="warn", detail="rejected (400)", data={"class": "rejected"}
        )
    if not r.ok:
        return CheckResult(id="thinking_token_budget", status="unknown", detail=f"HTTP {r.status}")
    n = _reasoning_tokens(r)
    if n == 0:
        return CheckResult(id="thinking_token_budget", status="unknown", detail="no reasoning observed")
    if n <= budget + 16:
        return CheckResult(
            id="thinking_token_budget",
            status="ok",
            detail=f"honoured (reasoning_tokens={n} for budget {budget})",
            data={"class": "honoured", "reasoning_tokens": n},
        )
    return CheckResult(
        id="thinking_token_budget",
        status="warn",
        detail=f"ignored (reasoning_tokens={n} for budget {budget})",
        data={"class": "ignored", "reasoning_tokens": n},
    )


def _check_native_finish(c: _Client, off: dict[str, Any]) -> CheckResult:
    r = c.chat(
        "Count from one to one hundred in words.",
        max_tokens=5,
        **off,
    )
    if (t := _transport("native_finish_reason", r)) is not None:
        return t
    if not r.ok:
        return CheckResult(id="native_finish_reason", status="unknown", detail=f"HTTP {r.status}")
    ch = _choice(r)
    native = _psf(r).get("native_finish_reason") or ch.get("native_finish_reason")
    if native:
        return CheckResult(
            id="native_finish_reason",
            status="ok",
            detail=f"exposed: {native}",
            data={"native_finish_reason": native},
        )
    if "stop_reason" in ch:
        # a bare vLLM: its own `stop_reason` field (null on a max_tokens cut) carries a repetition stop, and
        # the capture transport records it (owner report: the LiteLLM-only reading warned wrongly here)
        return CheckResult(
            id="native_finish_reason",
            status="ok",
            detail=f"exposed via vLLM stop_reason (finish_reason={ch.get('finish_reason')!r})",
        )
    return CheckResult(
        id="native_finish_reason",
        status="warn",
        detail=(
            f"finish_reason is reported ({ch.get('finish_reason')!r}), but no native stop detail is "
            "(LiteLLM native_finish_reason / vLLM stop_reason): a call stopped by repetition detection "
            "will look like one cut at max_tokens"
        ),
    )


#: The budget the thinking_token_budget check asks for (a small one, so an honouring serve stops early).
BUDGET_PROBE = 32
#: The alias whose profile the generic (non-thinking) probes render "off" under: the strict-schema and
#: repetition probes stand for extraction, the finish-reason probe for generation.
EXTRACT_ALIAS = "km-extract-1"
GENERATE_ALIAS = "km-generate"


def _check_reasoning(
    km_toml: str | Path | None,
) -> tuple[CheckResult, ReasoningTable | None, dict[str, Any] | None]:
    try:
        table = _reasoning.load_table(km_toml)
        rec = _reasoning.record(table)
    except _reasoning.ReasoningUnresolved as exc:
        return (
            CheckResult(
                id="reasoning_profile",
                status="fail",
                detail=f"the reasoning profile cannot be resolved: {exc}; no run can start",
                blocks=list(SUITES),
            ),
            None,
            None,
        )
    per = ", ".join(f"{a}={v['profile']}@{v['digest'][:12]}" for a, v in rec["aliases"].items())
    return CheckResult(id="reasoning_profile", status="ok", detail=per, data=rec), table, rec


def _wire_groups(table: ReasoningTable) -> list[list[str]]:
    """The aliases grouped by their off/on wire fields (first-seen order): one group per distinct switch.

    Profiles with the same switch but another ``budget_field`` / ``can_disable`` share one leg pair: a group's
    ``can_disable`` is the all() of its members, and the budget probe covers the first budgeted alias only."""
    groups: dict[str, list[str]] = {}
    for alias in _reasoning.ALIASES:
        key = json.dumps(
            [_reasoning.render_fields(table, alias, False), _reasoning.render_fields(table, alias, True)],
            sort_keys=True,
        )
        groups.setdefault(key, []).append(alias)
    return list(groups.values())


def _unsent(cid: str) -> CheckResult:
    return CheckResult(
        id=cid, status="unknown", detail="not sent: the reasoning profile could not be resolved"
    )


def run_preflight(
    base_url: str,
    model: str,
    api_key: str = "",
    *,
    timeout: float = 120.0,
    km_toml: str | Path | None = None,
) -> PreflightReport:
    """``km_toml``: the km.toml whose reasoning table the run will use (TOML text, or a path read here);
    ``None`` = no km.toml, so the code-default table (direct / test use; the API passes the frozen snapshot).
    """
    c = _Client(base_url, model, api_key, timeout)
    report = PreflightReport(base_url=base_url, model=model)
    try:
        report.checks.append(_check_models(c, report, window_floors_for(km_toml)))
        check, table, rec = _check_reasoning(km_toml)
        report.checks.append(check)
        report.reasoning = rec
        if table is None:
            report.checks.append(_unsent("json_schema"))
            report.checks.append(_unsent("repetition_detection"))
            absent, _ = _think_leg(c, "absent", {})
            report.checks += [absent, _unsent("thinking_false"), _unsent("thinking_true")]
            report.checks += [_unsent("thinking_token_budget"), _unsent("native_finish_reason")]
            return report
        extract_off = _reasoning.render_fields(table, EXTRACT_ALIAS, False)
        report.checks.append(_check_strict_schema(c, extract_off))
        report.checks.append(_check_repetition(c, extract_off))
        absent, _ = _think_leg(c, "absent", {})
        report.checks.append(absent)
        groups = _wire_groups(table)
        legs: list[CheckResult] = []
        true_by_alias: dict[str, _Resp] = {}
        for group in groups:
            lead = group[0]
            prof = table.profile_for(lead)
            suffix = "" if len(groups) == 1 else f"@{prof.name}"
            suites = {_reasoning.ALIAS_SUITE[a] for a in group}
            off_blocks = tuple(s for s in ("adjudication", "generate", "extract") if s in suites)
            false_, _ = _think_leg(
                c,
                "false",
                _reasoning.render_fields(table, lead, False),
                suffix=suffix,
                off_blocks=off_blocks,
                can_disable=all(table.profile_for(a).can_disable for a in group),
            )
            true_, true_resp = _think_leg(
                c, "true", _reasoning.render_fields(table, lead, True), suffix=suffix
            )
            legs += [false_, true_]
            for a in group:
                true_by_alias[a] = true_resp
        report.checks += legs
        budgeted = [a for a in _reasoning.ALIASES if table.profile_for(a).budget_field]
        if budgeted:
            a = budgeted[0]
            on_budget = _reasoning.render_fields(table, a, True, budget=BUDGET_PROBE)
            report.checks.append(_check_budget(c, true_by_alias[a], on_budget, BUDGET_PROBE))
        else:
            report.checks.append(
                CheckResult(
                    id="thinking_token_budget",
                    status="unknown",
                    detail="no alias's reasoning profile names a budget field; nothing to check",
                )
            )
        report.checks.append(_check_native_finish(c, _reasoning.render_fields(table, GENERATE_ALIAS, False)))
    finally:
        c.http.close()
        report.calls = c.calls
    return report
