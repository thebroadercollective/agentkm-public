"""One unit through the PRODUCTION extraction path, recorded, and reduced to a text-free capture.

**The production path, unchanged.** ``run_unit_output`` builds the three inputs the extract stage handler would have
read from the database (``ExtractDoc``, ``Job``, ``StageContext``) out of a pack item and calls
``km.claims.extract.prepare_extract`` — the stage's own prepare half: the saturation loop, the batch planner, the
prompt render, validation, repair, grounding, the support validator and its judge, all as deployed, with the deployed
``[extraction]`` settings. It writes no database row. The one setting overridden is ``claim_capture`` (forced off):
that lever only writes a file under the production tree and moves no request byte; the override is recorded.

**The recording client.** ``RecordingLLM`` wraps the gateway client (``km.common.llm.LLMClient`` in a live run, a
stub in the tests) and forwards every call UNCHANGED — it is a delegating wrapper, the request body stays the
caller's. Before a call goes out it reads the call's thinking setting off the body (``absent`` / ``false`` / ``true``)
and asks the run's ledger to admit it: a setting other than the one DECLARED for the run, or a call past the run's
ceiling, stops the run before the request is sent. So every call of a reading carries a stated thinking setting, in
the ledger and in the reading, and none is sent that the operator did not declare. The wrapper never ADDS the
chat-template switch: the question is how the production call behaves, and production's extract call site does not
send it today (registry row OI-798 holds that decision).

**Text-free capture.** A capture keeps, per chunk, each stored claim's assertion hash, chunk-local span and sighting
passes, plus the pass records and numeric counters. No quote, no value, no chunk text. The text-bearing prepare
output can be handed to a sink that writes it under ``local-only/``.
"""

from __future__ import annotations

import copy
import dataclasses
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from passrecall import match
from passrecall.pack import PackItem

if TYPE_CHECKING:
    from km.common.config import Config

__all__ = [
    "JUDGE_SCHEMA_NAME",
    "THINKING_STATES",
    "CallCeilingReached",
    "CallLedger",
    "RecordingLLM",
    "RunStopped",
    "ThinkingMismatch",
    "call_kind",
    "capture_from_output",
    "run_unit",
    "run_unit_output",
    "thinking_state",
]

#: The three thinking settings a request body can state. ``absent`` = no chat-template switch: the serve's default.
THINKING_STATES: tuple[str, ...] = ("absent", "false", "true")
#: The response-format name of production's support-judge request (``km.claims.support_judge.extra_body``).
JUDGE_SCHEMA_NAME = "km_support_judge"
#: Numeric doc counters kept in a capture (anything else in ``doc_counters`` is dropped).
_COUNTER_KEYS = (
    "total_chunks",
    "raw_claims",
    "grounding_failures",
    "grounded_claims",
    "truncation_failures",
    "json_failures",
    "citation_fail_rate",
    "json_validity",
    "sibling_reattributed",
)
_PASS_KEYS = (
    "pass_no",
    "valid_pass_no",
    "phase",
    "invalid_pass",
    "invalid_reason",
    "group_size",
    "claims_emitted",
    "claims_new",
    "spans_new",
    "citation_fail_rate",
    "truncation_failures",
    "stop_reason",
)


class RunStopped(RuntimeError):
    """The run's stop rule fired: no further call is sent on this ledger."""


class ThinkingMismatch(RunStopped):
    """A call's thinking setting is not the one declared for the run."""


class CallCeilingReached(RunStopped):
    """The run's registered call ceiling, or its output-token ceiling, was reached."""


class _Generates(Protocol):
    def generate_verbose(
        self,
        messages: list[dict],
        *,
        model: str = ...,
        max_tokens: int = ...,
        temperature: float = ...,
        extra_body: dict | None = ...,
        read_timeout_s: float | None = ...,
        max_retry_tokens: int | None = ...,
    ) -> tuple[str, str | None, str | None]: ...


def thinking_state(extra_body: Mapping[str, Any] | None) -> str:
    """The thinking setting a request body states: ``absent`` when it carries no ``enable_thinking`` switch."""
    ctk = (extra_body or {}).get("chat_template_kwargs")
    if not isinstance(ctk, Mapping) or "enable_thinking" not in ctk:
        return "absent"
    return "true" if ctk["enable_thinking"] else "false"


def call_kind(messages: list[dict], extra_body: Mapping[str, Any] | None) -> str:
    """``support_judge`` | ``extract_repair`` (the request carries the model's prior answer) | ``extract``."""
    rf = (extra_body or {}).get("response_format")
    name = ((rf or {}).get("json_schema") or {}).get("name") if isinstance(rf, Mapping) else None
    if name == JUDGE_SCHEMA_NAME:
        return "support_judge"
    if any(m.get("role") == "assistant" for m in messages):
        return "extract_repair"
    return "extract"


class CallLedger:
    """The run's call record and its two refusals (thinking setting, call ceiling). Thread-safe.

    ``expect_thinking`` maps ``"extract"`` (the batch call and its repair) and ``"support_judge"`` to the declared
    setting; ``None`` records without refusing (used to READ what production sends, never for a reading)."""

    def __init__(
        self,
        *,
        expect_thinking: Mapping[str, str] | None,
        max_calls: int,
        max_completion_tokens: int = 0,
    ) -> None:
        if expect_thinking is not None:
            bad = {k: v for k, v in expect_thinking.items() if v not in THINKING_STATES}
            if bad or set(expect_thinking) != {"extract", "support_judge"}:
                raise ValueError(
                    f"declared thinking settings must cover extract and support_judge: {bad or expect_thinking}"
                )
        if max_calls < 1:
            raise ValueError(f"max_calls must be at least 1, got {max_calls}")
        self._expect = dict(expect_thinking) if expect_thinking is not None else None
        self._max_calls = int(max_calls)
        #: 0 = no token ceiling; else the run stops at the first call admitted after this many output tokens
        self._max_tokens = max(0, int(max_completion_tokens))
        self._tokens = 0
        self._lock = threading.Lock()
        self._admitted = 0
        self._records: list[dict[str, Any]] = []
        self._stopped: str | None = None

    @property
    def stopped(self) -> str | None:
        with self._lock:
            return self._stopped

    def admit(self, kind: str, state: str, unit: str) -> int:
        """Admit one call (returns its sequence number) or raise :class:`RunStopped` — BEFORE the request is sent."""
        with self._lock:
            if self._stopped is not None:
                raise RunStopped(self._stopped)
            if self._expect is not None:
                want = self._expect["support_judge" if kind == "support_judge" else "extract"]
                if state != want:
                    self._stopped = f"thinking setting of a {kind} call is {state!r}, the run declared {want!r} (unit {unit})"
                    raise ThinkingMismatch(self._stopped)
            if self._admitted >= self._max_calls:
                self._stopped = f"call ceiling reached: {self._max_calls} calls admitted"
                raise CallCeilingReached(self._stopped)
            if self._max_tokens and self._tokens >= self._max_tokens:
                self._stopped = f"output-token ceiling reached: {self._tokens} tokens recorded, ceiling {self._max_tokens}"
                raise CallCeilingReached(self._stopped)
            self._admitted += 1
            return self._admitted

    def record(self, rec: Mapping[str, Any]) -> None:
        with self._lock:
            self._records.append(dict(rec))
            if isinstance(rec.get("completion_tokens"), int):
                self._tokens += int(rec["completion_tokens"])

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return sorted((dict(r) for r in self._records), key=lambda r: int(r["seq"]))

    def summary(self) -> dict[str, Any]:
        recs = self.snapshot()
        tokens = [
            r["completion_tokens"] for r in recs if isinstance(r.get("completion_tokens"), int)
        ]
        extract = [r for r in recs if r.get("kind") != "support_judge"]
        return {
            "calls": len(recs),
            "max_calls": self._max_calls,
            "max_completion_tokens": self._max_tokens,
            "by_kind": dict(sorted(Counter(str(r["kind"]) for r in recs).items())),
            "thinking": dict(sorted(Counter(str(r["thinking"]) for r in recs).items())),
            # which engine answered each call, as the dispatcher reported it to the client
            "by_endpoint": dict(
                sorted(Counter(str(r.get("endpoint") or "unreported") for r in recs).items())
            ),
            "truncated": sum(1 for r in recs if r.get("truncated")),
            "extract_calls": len(extract),
            "extract_truncated": sum(1 for r in extract if r.get("truncated")),
            "errors": dict(
                sorted(Counter(str(r["error_class"]) for r in recs if r.get("error_class")).items())
            ),
            "completion_tokens": sum(tokens),
            "calls_with_usage": len(tokens),
            "stopped": self.stopped,
        }


class RecordingLLM:
    """A delegating wrapper around the gateway client: admits, forwards the caller's call unchanged, records."""

    def __init__(self, inner: _Generates, ledger: CallLedger, unit: str) -> None:
        self._inner = inner
        self._ledger = ledger
        self._unit = unit

    @property
    def last_endpoint(self) -> str | None:
        return getattr(self._inner, "last_endpoint", None)

    @last_endpoint.setter
    def last_endpoint(self, value: str | None) -> None:
        try:
            setattr(self._inner, "last_endpoint", value)  # noqa: B010 — the Protocol names the one method only
        except Exception:  # noqa: BLE001 — a stand-in that refuses the attribute keeps its own semantics
            pass

    def generate_verbose(
        self,
        messages: list[dict],
        *,
        model: str = "km-generate",
        max_tokens: int = 1024,
        temperature: float = 0.0,
        extra_body: dict | None = None,
        read_timeout_s: float | None = None,
        max_retry_tokens: int | None = None,
    ) -> tuple[str, str | None, str | None]:
        kind = call_kind(messages, extra_body)
        state = thinking_state(extra_body)
        seq = self._ledger.admit(kind, state, self._unit)
        rec: dict[str, Any] = {
            "seq": seq,
            "unit": self._unit,
            "kind": kind,
            "model": model,
            "max_tokens": int(max_tokens),
            "temperature": float(temperature),
            "thinking": state,
            "cache_bust": bool(((extra_body or {}).get("cache") or {}).get("no-cache")),
            "guided": isinstance((extra_body or {}).get("response_format"), Mapping),
        }
        t0 = time.monotonic()
        try:
            text, finish, stop = self._inner.generate_verbose(
                messages,
                model=model,
                max_tokens=max_tokens,
                temperature=temperature,
                extra_body=extra_body,
                read_timeout_s=read_timeout_s,
                max_retry_tokens=max_retry_tokens,
            )
        except Exception as exc:
            rec.update(error_class=type(exc).__name__, elapsed_s=round(time.monotonic() - t0, 3))
            self._ledger.record(rec)
            raise
        usage = getattr(self._inner, "last_usage", None)
        tokens = usage.get("completion_tokens") if isinstance(usage, Mapping) else None
        rec.update(
            finish=finish,
            stop=stop,
            truncated=finish == "length" or stop == "repetition_detected",
            out_chars=len(text or ""),
            completion_tokens=int(tokens) if isinstance(tokens, int) else None,
            endpoint=self.last_endpoint,
            elapsed_s=round(time.monotonic() - t0, 3),
            error_class=None,
        )
        self._ledger.record(rec)
        return text, finish, stop

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _capture_off(cfg: Config) -> Config:
    """``cfg`` with ``[extraction].claim_capture`` forced off (a copy; the caller's config is untouched)."""
    toml = copy.deepcopy(dict(cfg.toml))
    toml.setdefault("extraction", {})["claim_capture"] = False
    return dataclasses.replace(cfg, toml=toml)


def _jsonable(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _jsonable(dataclasses.asdict(value))
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        seq = sorted(value, key=str) if isinstance(value, set | frozenset) else value
        return [_jsonable(v) for v in seq]
    if isinstance(value, uuid.UUID | Path):
        return str(value)
    return value


def run_unit_output(
    item: PackItem, cfg: Config, llm: Any, *, prompt_variant: str | None = None
) -> dict[str, Any]:
    """``prepare_extract`` on one pack item: the stage's prepare half, unchanged. TEXT-BEARING result (the stored
    claim set per chunk, before resolve) — keep it under ``local-only/`` or reduce it with
    :func:`capture_from_output`. ``prompt_variant`` (session 146 B1) is handed to ``prepare_extract`` only when set
    (the extraction prompt variant, ``km.claims.unit_extract_xp1``); None = today's call byte for byte."""
    from km.claims.extract import ExtractChunk, ExtractDoc, prepare_extract
    from km.orchestrator.core import Job, StageContext

    chunks = [
        ExtractChunk(
            chunk_id=uuid.UUID(c.chunk_id),
            seq=c.seq,
            kind=c.kind,
            language=c.language,
            section=c.section,
            text=c.text,
            char_start=c.char_start,
            char_end=c.char_end,
            token_count=c.token_count,
            page=c.page,
        )
        for c in sorted(item.chunks, key=lambda c: c.seq)
    ]
    doc = ExtractDoc(
        doc_id=uuid.UUID(item.doc_id),
        sha256=item.doc_sha256,
        source_type=item.source_type,
        reference_plane=item.reference_plane,
        chunks=chunks,
        known_attributes=[dict(a) for a in item.known_attributes],
        known_concepts=list(item.known_concepts) if item.known_concepts is not None else None,
        known_attributes_meta={
            "selector": "passrecall-pack",
            "n_selected": len(item.known_attributes),
        },
    )
    # The chunk offsets index the document's canonical text; the pack carries the slice from canon_base on. The
    # padding is spaces on one line: same offsets, and every span production verifies lies inside the slice.
    canon = " " * item.canon_base + item.canon_text
    job = Job(job_id=0, stage="extract", doc_id=doc.doc_id, payload={}, attempts=1, priority=5)
    nowhere = Path(
        "/nonexistent/passrecall"
    )  # the prepare half reads and writes no file with capture off
    ctx = StageContext(
        config=_capture_off(cfg),
        llm=llm,
        derived_dir=nowhere,
        raw_dir=nowhere,
        heartbeat=lambda: None,
    )
    variant_kw: dict[str, Any] = (
        {} if prompt_variant is None else {"prompt_variant": prompt_variant}
    )
    prep = prepare_extract(doc, canon, ctx, job, **variant_kw)
    return {
        "item_id": item.item_id,
        "payloads": {
            str(cid): _jsonable(p)
            for cid, p in sorted(prep.payloads.items(), key=lambda kv: str(kv[0]))
        },
        "doc_counters": _jsonable(prep.doc_counters),
        "pass_records": _jsonable(prep.pass_records),
        "per_chunk_valid_passes": _jsonable(prep.per_chunk_valid_passes),
        "n_passes": prep.n_passes,
        "stop_reason": prep.stop_reason,
        "saturation_alert": prep.saturation_alert,
        "stop_signal": prep.stop_signal,
        "stop_epsilon": prep.stop_epsilon,
        "support_validator": prep.support_validator,
        "fanout_samples": _jsonable(prep.fanout_samples),
        "overrides": {"extraction.claim_capture": False},
    }


def capture_from_output(
    item: PackItem, output: Mapping[str, Any], *, replicate: int, label: str | None = None
) -> dict[str, Any]:
    """Reduce a prepare output (live, or a STORED one of the same shape) to the text-free capture the scorer reads."""
    payloads = {str(k): v for k, v in (output.get("payloads") or {}).items()}
    chunks: dict[str, dict[str, Any]] = {}
    for c in item.chunks:
        p = payloads.get(c.chunk_id)
        if p is None:
            chunks[c.chunk_id] = {"valid": False, "claims": []}
            continue
        recs = [
            {
                "key": match.claim_key(cl),
                "s": int(cl["char_start"]) - c.char_start,
                "e": int(cl["char_end"]) - c.char_start,
                "passes": sorted({int(x) for x in (cl.get("sighting_passes") or [1])}),
            }
            for cl in (p.get("claims") or [])
        ]
        recs.sort(key=lambda r: (r["s"], r["e"], r["key"]))
        chunks[c.chunk_id] = {"valid": True, "claims": recs}
    counters = output.get("doc_counters") or {}
    return {
        "item_id": item.item_id,
        "replicate": int(replicate),
        "label": label,
        "n_passes": output.get("n_passes"),
        "stop_reason": output.get("stop_reason"),
        "saturation_alert": output.get("saturation_alert"),
        "stop_signal": output.get("stop_signal"),
        "stop_epsilon": output.get("stop_epsilon"),
        "support_validator": output.get("support_validator"),
        "pass_records": [
            {k: r.get(k) for k in _PASS_KEYS if k in r} for r in (output.get("pass_records") or [])
        ],
        "per_chunk_valid_passes": {
            str(k): [int(x) for x in v]
            for k, v in (output.get("per_chunk_valid_passes") or {}).items()
        },
        "doc_counters": {
            k: counters[k]
            for k in sorted(counters)
            if (k in _COUNTER_KEYS or str(k).startswith("support_"))
            and isinstance(counters[k], int | float)
        },
        "overrides": dict(output.get("overrides") or {}),
        "chunks": chunks,
        "error_class": None,
    }


def run_unit(
    item: PackItem,
    replicate: int,
    cfg: Config,
    llm: Any,
    *,
    raw_sink: Callable[[int, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """One unit: the production prepare half on ``item``, reduced to its text-free capture. ``raw_sink`` (optional)
    receives ``(replicate, text-bearing output)`` for a local-only record. Exceptions propagate to the driver."""
    output = run_unit_output(item, cfg, llm)
    if raw_sink is not None:
        raw_sink(replicate, output)
    return capture_from_output(item, output, replicate=replicate)
