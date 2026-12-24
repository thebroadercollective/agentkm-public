"""The km-verify second opinion (session 138 lane L-B, B8 / OI-785; owner ruling R-138-13; plan PLAN-UI-r1 §6 B8 +
r2 folds B-2, B-3, M-8; addendum D-IMPL-394).

"Verify this answer" sends the question, the DELIVERED answer and — with ``include_sources`` — the cited passages to
the ``km-verify`` gateway alias and returns a per-claim verdict list, rendered in the UI as "Second opinion from
<provider>" (never "verified").

Session 139 (owner direction, prompt ``verifier-v2``): the verifier does NOT see the corpus or the passages the answer
was built from (``include_sources`` defaults to false). It splits the answer into factual claims and judges each on
two criteria: ACCURACY (``yes`` / ``no`` + the correct information / ``indeterminate`` — ``disputed`` among sources, or
``unknown`` to the verifier) and RELEVANCE to the question (``yes`` / ``tangential`` / ``no``). That the truth may not
exist in the corpus, or may be unknown to the verifier, is an accepted limitation. Rows written under ``verifier-v1``
(single ``verdict`` field) are returned as stored; the UI renders both shapes.

LOCALITY (invariant 6 / NFR-1). The call goes through the LiteLLM gateway like every model call (``km.common.llm``,
dispatcher-admitted, capability ``verify``). The alias MAY route to an EXTERNAL provider: that is the audited,
admin-only, opt-in exception R-138-13 allows, and it is opt-in by FILE — without ``deploy/local/verify.toml``
(gitignored; template ``deploy/local.example/verify.toml``) the feature is disabled: the config route says
``enabled: false`` and the verify route refuses (409) before anything is read or sent. The provider key lives in the
owner's LiteLLM route; the file holds at most a gateway VIRTUAL key.

AUDIT. Every attempted call writes an ``answer.verify`` audit row with outcome ``attempt`` in its own transaction
BEFORE the call (session 138 lane L-FIX, review MINOR-3), then an outcome row (``ok`` / ``parse_error`` / ``error``
with the error class — dispatcher refusals included, review MAJOR-1) carrying actor, trace, alias, the gateway-reported
model identity verbatim, the external flag, include_sources (as actually SENT — MAJOR-2's fallback records false plus
``sources_omitted_reason``), prompt sha. A successful call also writes one ``km.answer_verifications`` row
(0062), in the SAME transaction as its audit row; the pipeline's ``answers.post_check`` is never touched (M-8).
No DB transaction is held across the model call.

STOP REASONS. The reply's stop reason is read before its text: a refusal, a cut at the output limit or an unknown
reason writes NO verification row, an outcome row naming it (``refused`` / ``cut_off`` / ``schema_failed`` /
``unknown_stop``, with the raw reasons) and answers 502 with a plain sentence; nothing is sent again here.

SENDS PER CLICK. One click is one call of the client, and the client may send it again. A send that may have been
billed is repeated in ONE case only, an EMPTY reply cut at the limit (once), so a click pays for at most 2 replies of
``VerifyConfig.max_tokens``. A read timeout, or a 5xx / dropped connection after ``[llm.transient_retry].late_s``, is
final (:class:`VerifyLLMClient`). A failure before any generation (connect error, 429, a quick 5xx) keeps the client's
retry ladder.

TESTS NEVER CALL A MODEL: the client (``request_verify_llm``) and the identity read (``request_verify_identity``) are
FastAPI dependency seams the tests override.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import os
import re
import time
import tomllib
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, NoReturn
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text

from km.api.auth import UserCtx
from km.api.deps import (
    audit,
    request_engine,
    require_scope_admin,
    require_scope_user,
    require_user,
)
from km.api.trace_access import answer_block, load_accessible_trace, require_accessible_trace
from km.common.config import REPO_ROOT
from km.common.db import current_plane
from km.common.llm import LLMClient, LLMEmptyAnswer, LLMError, thinking_kwargs
from km.dispatch.client import DispatcherUnavailable, DispatchGroupDown, EngineNotServed
from km.retrieval.composer import sanitize_page_prose
from km.retrieval.coverage import answer_body

router = APIRouter(tags=["verify"])
log = logging.getLogger(__name__)

VERIFY_ALIAS = "km-verify"
#: The gateway-ledger purpose stamped on the verify call (OI-363).
VERIFY_PURPOSE = "verify"
#: Overridable for a non-default install; the tests point it at a tmp file.
VERIFY_CONFIG_ENV = "KM_VERIFY_CONFIG"
DEFAULT_CONFIG_PATH = REPO_ROOT / "deploy" / "local" / "verify.toml"
PROMPT_PATH = REPO_ROOT / "prompts" / "verifier" / "v2.md"
PROMPT_ID = "verifier-v2"
#: verifier-v2 per-claim labels (session 139 owner direction).
ACCURACY = ("yes", "no", "indeterminate")
INDETERMINATE_REASONS = ("disputed", "unknown")
RELEVANCE = ("yes", "tangential", "no")
#: Bounds on what is SENT: each source and the whole source block (the answer itself is sent whole).
SOURCE_MAX_CHARS = 4000
SOURCES_TOTAL_MAX_CHARS = 60_000
#: A long answer can carry 40+ claims, each with two notes and possibly a correction: session 139's live run cut a
#: ~8,000-char answer's reply off at 8,192 tokens (parse_error). This is the VISIBLE reply; see THINKING_TOKENS.
MAX_OUTPUT_TOKENS = 32_000
#: Added to MAX_OUTPUT_TOKENS on a route that thinks whatever the request says (``thinking_switch = false``: Claude
#: Opus 5.5 / 5.6 always think, and thinking counts toward ``max_tokens`` although it is never returned). A starting
#: figure, not a measurement: half the visible budget again. ``max_tokens`` is a ceiling, not a spend; a reply that
#: still hits it is reported as cut off (:func:`stop_problem`), never read as verdicts. The sum, 48,000, is under the
#: model's 128,000. By the Anthropic SDK's planning ceiling (3,600 s for 128,000 tokens) it is 1,350 s, inside the
#: client's 1,900 s read timeout for a route with no stated gateway timeout and km-dispatch's 3,800 s forward.
THINKING_TOKENS = 16_000
#: Stored only when the reply could not be parsed (diagnosis), bounded.
RAW_EXCERPT_CHARS = 4000


@dataclass(frozen=True)
class VerifyConfig:
    alias: str
    provider: str
    external: bool
    include_sources: bool
    gateway_virtual_key: str | None = None
    #: Send the vLLM chat-template ``enable_thinking=false`` switch (``chat_template_kwargs``). A non-vLLM provider
    #: (e.g. Anthropic behind LiteLLM) rejects that field with a 400, so its route sets ``thinking_switch = false``.
    thinking_switch: bool = True
    #: The sampling temperature the file states; None = the key is absent. What is sent: :attr:`request_temperature`.
    temperature: float | None = None

    @property
    def max_tokens(self) -> int:
        """The request's ``max_tokens``: the visible reply, plus room for thinking where it cannot be turned off."""
        return MAX_OUTPUT_TOKENS + (0 if self.thinking_switch else THINKING_TOKENS)

    @property
    def request_temperature(self) -> float | None:
        """The request's ``temperature`` (None = not sent): the stated one; else 0.0 for a vLLM route
        (``thinking_switch = true``), whose engine would otherwise sample at its own default; else none, because
        Claude Opus 5.5 / 5.6 answer 400 to any sampling parameter."""
        if self.temperature is not None:
            return self.temperature
        return 0.0 if self.thinking_switch else None


class VerifyConfigError(ValueError):
    """deploy/local/verify.toml exists but is not a valid config (the feature then stays disabled, loudly)."""


def config_path() -> Path:
    return Path(os.environ.get(VERIFY_CONFIG_ENV) or DEFAULT_CONFIG_PATH)


def load_verify_config(path: Path | None = None) -> VerifyConfig | None:
    """The config, ``None`` when the file is absent (disabled). A present-but-invalid file raises
    :class:`VerifyConfigError` (never silently half-enabled)."""
    p = path or config_path()
    if not p.is_file():
        return None
    try:
        raw = tomllib.loads(p.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise VerifyConfigError(f"{p}: unreadable ({type(exc).__name__})") from exc
    alias = raw.get("alias", VERIFY_ALIAS)
    if alias != VERIFY_ALIAS:
        raise VerifyConfigError(f"{p}: alias must be {VERIFY_ALIAS!r} (the registered stable name)")
    provider = raw.get("provider")
    if not isinstance(provider, str) or not provider.strip():
        raise VerifyConfigError(f"{p}: provider must be a non-empty string")
    external = raw.get("external")
    include = raw.get("include_sources", False)
    thinking_switch = raw.get("thinking_switch", True)
    if not (
        isinstance(external, bool)
        and isinstance(include, bool)
        and isinstance(thinking_switch, bool)
    ):
        raise VerifyConfigError(
            f"{p}: external, include_sources and thinking_switch must be booleans"
        )
    key = raw.get("gateway_virtual_key")
    if key is not None and (not isinstance(key, str) or not key.strip()):
        raise VerifyConfigError(f"{p}: gateway_virtual_key must be a non-empty string when present")
    temperature = raw.get("temperature")
    if temperature is not None and (
        isinstance(temperature, bool)
        or not isinstance(temperature, int | float)
        or not 0 <= temperature <= 2
    ):
        raise VerifyConfigError(f"{p}: temperature must be a number from 0 to 2 when present")
    unknown = set(raw) - {
        "alias",
        "provider",
        "external",
        "include_sources",
        "gateway_virtual_key",
        "thinking_switch",
        "temperature",
    }
    if unknown:
        raise VerifyConfigError(f"{p}: unknown keys {sorted(unknown)}")
    return VerifyConfig(
        alias=alias,
        provider=provider.strip(),
        external=external,
        include_sources=include,
        gateway_virtual_key=key.strip() if isinstance(key, str) else None,
        thinking_switch=thinking_switch,
        temperature=None if temperature is None else float(temperature),
    )


def _config_or_none() -> VerifyConfig | None:
    try:
        return load_verify_config()
    except VerifyConfigError:
        log.warning("km-verify config invalid; the feature stays DISABLED", exc_info=True)
        return None


# ------------------------------------------------------------------ dependency seams (tests override)


class VerifyLLMClient(LLMClient):
    """The product client with one difference: a send that may have been billed is never repeated after it failed.

    ``LLMClient`` re-sends a read timeout when the gateway states no timeout for the alias, because its fallback value
    may simply be too short; and it allows a late failure one re-send. km-verify can be an external, billed route and a
    person is waiting, so here both are final. Only this route builds this class: every other alias keeps the shared
    rules, and the request bodies are the same."""

    def generating_default(self, model: str) -> tuple[float, bool]:
        return super().generating_default(model)[0], True  # anchored = its expiry is final

    def _late_final(self, long_ladder: bool, i: int, granted: float) -> bool:
        return time.monotonic() - granted >= self.transient.late_s


def request_verify_llm() -> Iterator[LLMClient]:
    """A client for ONE verify call, closed after the request. With a gateway virtual key configured, that key is the
    bearer for this call only (it never replaces KM_LLM_API_KEY anywhere else)."""
    from km.api import app as app_module

    cfg = app_module.load_config()
    vc = _config_or_none()
    if vc is not None and vc.gateway_virtual_key:
        cfg = dataclasses.replace(cfg, llm_api_key=vc.gateway_virtual_key)
    client = VerifyLLMClient(cfg, purpose=VERIFY_PURPOSE)
    try:
        yield client
    finally:
        client.close()


def request_verify_identity():
    """``() -> str | None``: the gateway-reported model behind the alias — the ``/model/info`` route's served name,
    VERBATIM (never ``id == alias``, recurring mistake 5). A read through the gateway, never host-direct."""

    def read() -> str | None:
        from km.api import app as app_module
        from km.common.serving import gateway_alias_routes

        cfg = app_module.load_config()
        try:
            route = gateway_alias_routes(cfg.llm_base_url, cfg.llm_api_key).get(VERIFY_ALIAS)
            if route is not None:
                return route.served_name
            # An external provider route has no api_base, so the engine-route table leaves it out (session 139
            # probe: the owner's km-verify route is ``anthropic/<model>``). Read its litellm_params.model verbatim.
            return provider_model_from_model_info(
                _fetch_model_info(cfg.llm_base_url, cfg.llm_api_key)
            )
        except Exception:  # noqa: BLE001 — an unread identity is recorded as None, never a failure
            log.warning("km-verify identity read failed", exc_info=True)
            return None

    return read


def _fetch_model_info(base_url: str | None, api_key: str | None) -> Any:
    """One read of the gateway's ``/model/info`` (local: the LiteLLM gateway); None when it cannot be read
    (``http_get_json`` never raises)."""
    from km.common.serving import http_get_json

    if not base_url:
        return None
    return http_get_json(
        base_url.rstrip("/").removesuffix("/v1") + "/model/info",
        headers={"Authorization": f"Bearer {api_key}"} if api_key else None,
        timeout_s=8.0,
    )


def provider_model_from_model_info(body: Any) -> str | None:
    """The ``litellm_params.model`` of the ``km-verify`` row(s) in a ``/model/info`` body, VERBATIM; None when the
    alias is absent, unreadable, or routed to more than one distinct model (ambiguous, OI-657 posture). PURE."""
    rows = (body or {}).get("data") if isinstance(body, dict) else body
    if not isinstance(rows, list):
        return None
    models = {
        str(((r.get("litellm_params") or {}) if isinstance(r, dict) else {}).get("model") or "")
        for r in rows
        if isinstance(r, dict) and r.get("model_name") == VERIFY_ALIAS
    }
    models.discard("")
    return models.pop() if len(models) == 1 else None


# ------------------------------------------------------------------ prompt


def _prompt() -> tuple[str, str]:
    body = PROMPT_PATH.read_text(encoding="utf-8")
    return body.strip(), hashlib.sha256(body.encode("utf-8")).hexdigest()


#: Context kept either side of a claim row's cited span (MINOR-7): the exact span plus a little surrounding text.
CLAIM_SPAN_CONTEXT_CHARS = 300
#: Why a configured include_sources call was sent WITHOUT sources (MAJOR-2); recorded on the row and the audit ref.
SOURCES_OMITTED_NOT_RECONSTRUCTIBLE = "not_reconstructible"
SOURCES_OMITTED_NO_CITATIONS = "no_citations"
SOURCES_OMITTED_NO_RESOLVABLE = "no_resolvable_citations"


def _derived_dir() -> Path | None:
    try:
        from km.api import app as app_module

        return Path(app_module.load_config().paths["derived"])
    except Exception:  # noqa: BLE001 — no canon frame: the chunk-text frame is the fallback
        return None


def _claim_span(
    chunk_text: str,
    chunk_start: int,
    sha256: str | None,
    span: tuple[int, int],
    derived: Path | None,
) -> str:
    """The claim's CANONICAL span ``[char_start, char_end)`` with a little context (review MINOR-7). The canon artefact
    is the frame (the chunk viewer's own); without it, the chunk's text re-based on the chunk's canonical start."""
    a, b = span
    if derived is not None and sha256:
        from km.common.spanmap import canon_paths, read_canon_file

        txt_path, _ = canon_paths(derived, sha256)
        if txt_path.is_file():
            canon = read_canon_file(txt_path)
            lo = max(0, a - CLAIM_SPAN_CONTEXT_CHARS)
            hi = min(len(canon), b + CLAIM_SPAN_CONTEXT_CHARS)
            return canon[lo:hi]
    rel_a = max(0, min(a - chunk_start, len(chunk_text)))
    rel_b = max(rel_a, min(b - chunk_start, len(chunk_text)))
    lo = max(0, rel_a - CLAIM_SPAN_CONTEXT_CHARS)
    hi = min(len(chunk_text), rel_b + CLAIM_SPAN_CONTEXT_CHARS)
    return chunk_text[lo:hi]


def _source_texts(conn: Any, citations: list[dict]) -> dict[int, tuple[str, str]]:
    """``{cite_id: (title, text)}`` for the delivered citations — chunk text, a claim row's fact plus its cited span, a
    page's markdown at the revision the composer saw (``rev`` on the cite, MINOR-4) or, for an older answer whose cite
    carries no revision, the CURRENT revision (titled "(current page text)") — each bounded. Read-only, the caller's
    connection."""
    chunk_ids: dict[int, str] = {}
    page_ids: dict[int, tuple[str, int | None]] = {}
    claim_spans: dict[int, tuple[int, int]] = {}
    out: dict[int, tuple[str, str]] = {}
    for c in citations:
        cid = int(c["cite_id"])
        kind = c.get("kind")
        if kind == "page":
            rev = c.get("rev")
            page_ids[cid] = (
                c["ref_id"],
                rev if isinstance(rev, int) and not isinstance(rev, bool) else None,
            )
        elif kind == "claim_row":
            out[cid] = (str(c.get("title") or ""), str(c.get("value") or ""))
            chunk_ids[cid] = c["ref_id"]
            cs, ce = c.get("char_start"), c.get("char_end")
            if isinstance(cs, int) and isinstance(ce, int) and ce > cs:
                claim_spans[cid] = (cs, ce)
        else:
            chunk_ids[cid] = c.get("chunk_id") or c["ref_id"]
    if chunk_ids:
        rows = conn.execute(
            text(
                "SELECT c.chunk_id, c.text, c.char_start, d.sha256,"
                "       COALESCE(d.title, d.filename) AS title"
                "  FROM km.chunks c JOIN km.documents d USING (doc_id) WHERE c.chunk_id = ANY(:ids)"
            ),
            {"ids": [UUID(str(v)) for v in chunk_ids.values()]},
        ).all()
        by_id = {str(r.chunk_id): r for r in rows}
        derived = _derived_dir() if claim_spans else None
        for cid, chunk in chunk_ids.items():
            r = by_id.get(str(chunk))
            if cid in out:  # claim row: keep the fact, add the cited span (with context)
                title, fact = out[cid]
                passage = ""
                if r is not None:
                    span = claim_spans.get(cid)
                    passage = (
                        _claim_span(r.text, r.char_start, r.sha256, span, derived)
                        if span is not None
                        else r.text
                    )
                out[cid] = (title, f"{fact}\n{passage}".strip())
            elif r is not None:
                out[cid] = (r.title, r.text)
    if page_ids:
        rows = conn.execute(
            text(
                "SELECT p.page_id, r.rev, r.markdown, (r.rev = p.current_rev) AS is_current"
                "  FROM km.pages p JOIN km.page_revisions r ON r.page_id = p.page_id"
                " WHERE p.page_id = ANY(:ids)"
                "   AND (r.rev = p.current_rev OR r.rev = ANY(:revs))"
            ),
            {
                "ids": [UUID(str(pid)) for pid, _rev in page_ids.values()],
                "revs": sorted({rev for _pid, rev in page_ids.values() if rev is not None}),
            },
        ).all()
        # the words the composer saw: no marker, no id of a link (OI-1390, OI-1391)
        by_rev = {(str(r.page_id), r.rev): sanitize_page_prose(r.markdown) for r in rows}
        current = {str(r.page_id): sanitize_page_prose(r.markdown) for r in rows if r.is_current}
        titles = {int(c["cite_id"]): str(c.get("title") or "") for c in citations}
        for cid, (pid, rev) in page_ids.items():
            title = titles.get(cid, "")
            if rev is not None and (str(pid), rev) in by_rev:
                out[cid] = (title, by_rev[(str(pid), rev)])
            elif rev is None and str(pid) in current:
                out[cid] = (f"{title} (current page text)".strip(), current[str(pid)])
    return {k: (t, (body or "")[:SOURCE_MAX_CHARS]) for k, (t, body) in out.items()}


def _attr(value: str) -> str:
    """A title as a pseudo-XML attribute value (review NIT-11): no quote, angle bracket, ampersand or newline can break
    the block."""
    return (
        value.replace("&", "&amp;")
        .replace('"', "&quot;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\r", " ")
        .replace("\n", " ")
    )


def render_user_message(
    question: str, answer: str, sources: dict[int, tuple[str, str]] | None
) -> str:
    """The verifier's user turn. ``sources`` None (or empty — never an empty block, MAJOR-2) = the answer-only mode
    (the UI says which mode ran)."""
    parts = [f"<question>\n{question}\n</question>", f"<answer>\n{answer}\n</answer>"]
    if not sources:
        parts.append("No sources are provided: judge against your own reliable knowledge.")
    else:
        used = 0
        blocks = []
        for cid in sorted(sources):
            title, body = sources[cid]
            block = f'<source n="{cid}" title="{_attr(title)}">\n{body}\n</source>'
            if used + len(block) > SOURCES_TOTAL_MAX_CHARS:
                blocks.append(
                    f'<source n="{cid}" title="{_attr(title)}">(omitted: size bound)</source>'
                )
                continue
            used += len(block)
            blocks.append(block)
        parts.append("<sources>\n" + "\n".join(blocks) + "\n</sources>")
    return "\n\n".join(parts)


def sources_for_answer(
    conn: Any, ans: dict, include_sources: bool
) -> tuple[dict[int, tuple[str, str]] | None, str | None]:
    """``(sources, omitted_reason)``. With include_sources configured but NO resolvable source text (citations not
    reconstructible / none delivered / every cited chunk or page gone), the call falls back to the answer-only mode
    and says why (review MAJOR-2) — an empty sources block would grade every claim unsupported by construction."""
    if not include_sources:
        return None, None
    citations = ans.get("citations")
    if citations is None:
        return None, SOURCES_OMITTED_NOT_RECONSTRUCTIBLE
    if not citations:
        return None, SOURCES_OMITTED_NO_CITATIONS
    sources = _source_texts(conn, list(citations))
    if not sources:
        return None, SOURCES_OMITTED_NO_RESOLVABLE
    return sources, None


#: Stop reasons of a reply that ended normally (LiteLLM's OpenAI name and Anthropic's own); none stated = normal too.
NORMAL_STOPS = frozenset({"stop", "end_turn", "stop_sequence"})
#: The audit outcome of a reply that did NOT end normally, by stop reason (either vocabulary). Its text may be partial
#: and is never read as verdicts. Order = precedence when two signals disagree. This call sends no JSON schema, so
#: ``schema_enforcement_failed`` is not expected here; it is named so that it could never pass as an answer.
STOP_OUTCOMES: tuple[tuple[str, frozenset[str]], ...] = (
    ("refused", frozenset({"refusal", "content_filter"})),
    ("schema_failed", frozenset({"schema_enforcement_failed"})),
    ("cut_off", frozenset({"length", "max_tokens", "model_context_window_exceeded"})),
)
UNKNOWN_STOP = "unknown_stop"
#: What the admin reads for each outcome (the response's ``detail``; the UI shows it as is).
STOP_MESSAGES = {
    "refused": "The second-opinion model declined to check this answer (its safety filter stopped the reply)."
    " No second opinion was recorded.",
    "schema_failed": "The second-opinion model could not produce a reply in the required form."
    " No second opinion was recorded; you can try again.",
    "cut_off": "The second-opinion model reached its output limit before it finished, so its partial reply was"
    " discarded. No second opinion was recorded; a shorter answer may work.",
    UNKNOWN_STOP: "The second-opinion model stopped for a reason this system does not recognise, so its reply was"
    " discarded. No second opinion was recorded.",
}


def stop_problem(finish_reason: Any, stop_reason: Any) -> str | None:
    """The audit outcome of a reply that did not end normally, or None when it did. Both signals of
    ``LLMClient.generate_verbose`` are read and the worse one wins; a reason this code does not know is
    :data:`UNKNOWN_STOP`, never success. A non-string ``stop_reason`` is vLLM's stop-token id (a normal end). PURE."""
    seen = {r for r in (finish_reason, stop_reason) if isinstance(r, str) and r} - NORMAL_STOPS
    if not seen:
        return None
    return next((name for name, reasons in STOP_OUTCOMES if seen & reasons), UNKNOWN_STOP)


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def _label(value: Any, allowed: tuple[str, ...]) -> str | None:
    v = str(value or "").strip().lower()
    return v if v in allowed else None


def _opt_text(value: Any) -> str | None:
    if value is None:
        return None
    t = str(value).strip()
    return t if t and t.lower() not in ("null", "none", "n/a") else None


def parse_reply(reply: str) -> tuple[list[dict], str | None, bool]:
    """``(claims, summary, parse_error)`` for a ``verifier-v2`` reply. Tolerates a fenced block and prose around ONE
    JSON object. Every claim is normalised: an accuracy label outside the vocabulary becomes ``indeterminate`` with
    reason ``unknown`` (never a silent ``yes``); an ``indeterminate`` without a valid reason reads ``unknown``; a
    relevance label outside the vocabulary becomes None (shown as not judged); cite ids are ints only; ``correction``
    is kept only on an accuracy ``no``. PURE, never raises."""
    s = _FENCE.sub("", (reply or "").strip())
    start, end = s.find("{"), s.rfind("}")
    if start < 0 or end <= start:
        return [], None, True
    try:
        obj = json.loads(s[start : end + 1])
    except ValueError:
        return [], None, True
    items = obj.get("claims") if isinstance(obj, dict) else None
    if not isinstance(items, list):
        return [], None, True
    claims: list[dict] = []
    for it in items:
        if not isinstance(it, dict) or not str(it.get("claim") or "").strip():
            continue
        accuracy = _label(it.get("accuracy"), ACCURACY)
        reason = None
        if accuracy is None:
            accuracy, reason = "indeterminate", "unknown"
        elif accuracy == "indeterminate":
            reason = _label(it.get("indeterminate_reason"), INDETERMINATE_REASONS) or "unknown"
        raw_cites = it.get("cite_ids")
        cites: list[Any] = raw_cites if isinstance(raw_cites, list) else []
        claims.append(
            {
                "claim": str(it["claim"]).strip(),
                "cite_ids": [
                    int(c) for c in cites if isinstance(c, int) and not isinstance(c, bool)
                ],
                "accuracy": accuracy,
                "correction": _opt_text(it.get("correction")) if accuracy == "no" else None,
                "indeterminate_reason": reason,
                "accuracy_note": _opt_text(it.get("accuracy_note")) or "",
                "relevance": _label(it.get("relevance"), RELEVANCE),
                "relevance_note": _opt_text(it.get("relevance_note")) or "",
            }
        )
    summary = obj.get("summary")
    return claims, (str(summary).strip() or None) if summary is not None else None, False


# ------------------------------------------------------------------ routes


@router.get("/answers/verify/config")
def verify_config_route(user: Annotated[UserCtx, Depends(require_user)]) -> dict:
    """{enabled, external, provider, include_sources} for the UI; ``enabled=false`` when the file is absent/invalid."""
    vc = _config_or_none()
    if vc is None:
        return {"enabled": False, "external": False, "provider": None, "include_sources": False}
    return {
        "enabled": True,
        "external": vc.external,
        "provider": vc.provider,
        "include_sources": vc.include_sources,
    }


def _row_payload(r: Any) -> dict:
    v = r["verdicts"] if isinstance(r["verdicts"], dict) else {}
    return {
        "verification_id": r["verification_id"],
        "trace_id": r["trace_id"],
        "created_at": r["created_at"],
        "actor": r["actor"],
        "alias": r["alias"],
        "engine_identity": r["engine_identity"],
        "external": r["external"],
        "provider": v.get("provider"),
        "include_sources": r["include_sources"],
        "verdicts": v.get("verdicts") or [],
        "summary": v.get("summary"),
        "parse_error": bool(v.get("parse_error")),
        "sources_omitted_reason": v.get("sources_omitted_reason"),
        "schema": v.get("schema") or "verifier-v1",
    }


_VERIF_COLS = "verification_id, trace_id, actor, alias, engine_identity, external, include_sources, verdicts, created_at"


@router.post("/answers/{trace_id}/verify")
def verify_route(
    trace_id: UUID,
    user: Annotated[UserCtx, Depends(require_scope_admin)],
    llm: Annotated[LLMClient, Depends(request_verify_llm)],
    identity: Annotated[Any, Depends(request_verify_identity)],
) -> dict:
    # R-141b-11 (CONTRACTS 3.6): a personal-scope trace is NEVER verified externally. Refused at the top of the
    # route body — before the route reads the verify configuration, before the trace is looked up, before the
    # client is called — with the body of a missing trace, so nothing of a personal trace can reach the verifier
    # by this route. (The two dependencies above have run by then: request_verify_llm reads the verify
    # configuration and builds a client object; neither calls anything or touches the network.)
    if current_plane() == "personal":
        raise HTTPException(status_code=404, detail=f"trace {trace_id} not found")
    vc = _config_or_none()
    if vc is None:
        raise HTTPException(
            status_code=409,
            detail="Verify is not configured (deploy/local/verify.toml is absent or invalid)",
        )
    engine = request_engine()
    with engine.connect() as conn:  # read-only; closed before the model call
        trace = load_accessible_trace(conn, trace_id, user)
        # Review L-4 (c): verify never reads pictures, so none is looked up.
        ans = answer_block(conn, trace, pictures=False)
        if ans is None:
            raise HTTPException(status_code=409, detail=f"trace {trace_id} has no answer to verify")
        sources, omitted_reason = sources_for_answer(conn, ans, vc.include_sources)
    include_sources = sources is not None
    prompt_text, prompt_sha = _prompt()
    body = answer_body(ans["markdown"], ans["post_check"])
    messages = [
        {"role": "system", "content": prompt_text},
        {"role": "user", "content": render_user_message(trace["query"], body, sources)},
    ]
    engine_identity = identity()
    ref: dict[str, Any] = {
        "trace_id": str(trace_id),
        "alias": vc.alias,
        "engine_identity": engine_identity,
        "external": vc.external,
        "provider": vc.provider,
        "include_sources": include_sources,
        "sources_omitted_reason": omitted_reason,
        "prompt": PROMPT_ID,
        "prompt_sha": prompt_sha,
    }
    # Review MINOR-3: the ATTEMPT is audited in its own short transaction BEFORE anything can leave the network, so
    # "sent but never recorded" is impossible; the outcome row follows.
    with engine.begin() as conn:
        audit(conn, actor=user.user_id, action="answer.verify", ref={**ref, "outcome": "attempt"})

    def _audit_error(exc: BaseException) -> None:
        with engine.begin() as conn:
            audit(
                conn,
                actor=user.user_id,
                action="answer.verify",
                ref={**ref, "outcome": "error", "error_class": type(exc).__name__},
            )
        log.warning("km-verify call failed (%s)", type(exc).__name__, exc_info=True)

    def _refuse_reply(
        problem: str, finish: str | None, stop: str | None, cause: BaseException | None = None
    ) -> NoReturn:
        # No verification row: a reply that did not end normally is not a second opinion. The audit row names why.
        with engine.begin() as conn:
            audit(
                conn,
                actor=user.user_id,
                action="answer.verify",
                ref={**ref, "outcome": problem, "finish_reason": finish, "stop_reason": stop},
            )
        log.warning("km-verify reply discarded: %s (finish=%s stop=%s)", problem, finish, stop)
        raise HTTPException(status_code=502, detail=STOP_MESSAGES[problem]) from cause

    try:
        reply, finish, stop = llm.generate_verbose(
            messages,
            model=vc.alias,
            max_tokens=vc.max_tokens,
            max_retry_tokens=vc.max_tokens,  # review NIT-9: never double past the budget
            temperature=vc.request_temperature,
            extra_body={
                "cache": {"no-cache": True},
                **(thinking_kwargs(False) if vc.thinking_switch else {}),
            },
        )
    except EngineNotServed as exc:
        # Review MAJOR-1: the dispatcher refuses an alias the current phase does not serve (km-verify is retrieval-set
        # only) and an alias added since km-dispatch last started (adding an engine is restart-only).
        _audit_error(exc)
        raise HTTPException(
            status_code=409,
            detail=(
                "km-verify is not served in the current phase, or km-dispatch has not been restarted since the"
                " alias was added"
            ),
        ) from exc
    except LLMEmptyAnswer as exc:
        # Empty twice after a length end: the whole budget went into thinking (or the re-send ended another way).
        problem = stop_problem(exc.finish_reason, exc.stop_reason) or "cut_off"
        _refuse_reply(problem, exc.finish_reason, exc.stop_reason, exc)
    except (DispatcherUnavailable, DispatchGroupDown, LLMError, httpx.HTTPError) as exc:
        _audit_error(exc)
        raise HTTPException(status_code=502, detail="the verifier model is unavailable") from exc
    except Exception as exc:
        _audit_error(exc)  # any other class: audited, then re-raised (never an unaudited attempt)
        raise
    problem = stop_problem(finish, stop)
    if problem is not None:
        _refuse_reply(problem, finish, stop)
    verdicts, summary, parse_error = parse_reply(reply)
    stored: dict[str, Any] = {
        "verdicts": verdicts,
        "summary": summary
        if not parse_error
        else "The verifier's reply could not be read as a per-claim list.",
        "parse_error": parse_error,
        "provider": vc.provider,
        "sources_omitted_reason": omitted_reason,
        "schema": PROMPT_ID,
    }
    if parse_error:
        stored["raw_excerpt"] = (reply or "")[:RAW_EXCERPT_CHARS]
    vid = uuid.uuid4()
    with engine.begin() as conn:  # the verification row and its audit row commit together
        row = (
            conn.execute(
                text(
                    "INSERT INTO km.answer_verifications (verification_id, trace_id, actor, alias,"
                    " engine_identity, external, include_sources, prompt_sha, verdicts)"
                    " VALUES (:v, :t, :a, :al, :ei, :ex, :inc, :ps, CAST(:vd AS jsonb))"
                    f" RETURNING {_VERIF_COLS}"
                ),
                {
                    "v": vid,
                    "t": trace_id,
                    "a": user.user_id,
                    "al": vc.alias,
                    "ei": engine_identity,
                    "ex": vc.external,
                    "inc": include_sources,
                    "ps": prompt_sha,
                    "vd": json.dumps(stored, ensure_ascii=False),
                },
            )
            .mappings()
            .one()
        )
        audit(
            conn,
            actor=user.user_id,
            action="answer.verify",
            ref={
                **ref,
                "outcome": "parse_error" if parse_error else "ok",
                "verification_id": str(vid),
                "n_verdicts": len(verdicts),
            },
        )
    return _row_payload(row)


@router.get("/answers/{trace_id}/verifications")
def list_verifications(
    trace_id: UUID, user: Annotated[UserCtx, Depends(require_scope_user)]
) -> list[dict]:
    """Earlier second opinions on a trace, newest first (trace access rule: own user or admin, 404 otherwise)."""
    with request_engine().connect() as conn:
        require_accessible_trace(conn, trace_id, user)
        rows = (
            conn.execute(
                text(
                    f"SELECT {_VERIF_COLS} FROM km.answer_verifications"
                    " WHERE trace_id = :t ORDER BY created_at DESC LIMIT 50"
                ),
                {"t": trace_id},
            )
            .mappings()
            .all()
        )
    return [_row_payload(r) for r in rows]
