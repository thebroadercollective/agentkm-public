"""The follow-up interpreter (session 141 lane INTERP; DESIGN.md §6.2, API-CONTRACT.md §4; R-141-2 option A).

One km-generate call per FOLLOW-UP turn reads the new message against the conversation and answers which of three
kinds it is — ``drilldown`` (about something already said; ``focus_cites`` = the sources behind it), ``new_aspect``
(a new topic, or a correction) or ``reshape`` (same content, new form) — plus a standalone retrieval query written in
the user's language. :func:`interpret` is the whole stage:

1. a DETERMINISTIC pre-pass (:func:`named_cites`) finds ``[n]`` / "source n" / "источник n" / "fuente n" / "来源 n"
   in the user's text; only numbers the conversation's source table holds survive;
2. the call: thinking OFF (``thinking_kwargs(False)``), temperature 0, JSON-schema guided output
   (``response_format`` / ``json_schema``, the ``support_judge`` pattern — LiteLLM's cache key includes
   ``response_format``) plus the OI-57 cache bust, ``max_tokens`` = ``[conversation] interpreter_max_tokens``;
3. validation (:func:`validate_reply`); a RECEIVED reply that fails gets ONE retry; a second failure falls back to
   ``new_aspect`` with standalone = previous standalone query + " " + user_text, ``degraded`` True and the
   ``conversation.interpreter_failed`` warning in ``record["warnings"]`` (the turn writes it through
   ``record_warnings``);
4. ``focus_cites := named ∪ model`` validated against the source table (unknown numbers dropped and recorded), a
   named ``focus_turn`` validated against the visible turns, and the language check: the standalone query's detected
   language (:func:`km.retrieval.qlang.detect_query_language`) must equal ``query_language`` (the user text's) — a
   mismatch is RECORDED (``record["language"]``), never retried or degraded (DESIGN §5.2 [R1-F9]).

**Every LLM client exception propagates** (transport, 5xx, timeout, admission refusal, ``LLMEmptyAnswer``): a dead
plane is an error frame, never a degraded reading (DESIGN §6.2 [R1-F7]; OI-122).

The NFR-7 stamp is ``<role>-<id>`` from the resolved prompt's :meth:`~km.common.prompts.ResolvedPrompt.as_stamp`
(``conv_interpret-interpret-v1``) — NOT ``ResolvedPrompt.version_stamp``, which is ``composer-<id>`` for every role.

**Topic switch (R-141-21; API-CONTRACT 1.4 §8; prompt ``interpret-v2``).** The reply also carries a boolean
``topic_switch``: the follow-up is about a subject UNRELATED to the conversation so far, not a new aspect of the same
subject. A missing field reads False; a True on anything but a non-correction ``new_aspect`` is dropped and recorded
(``record["topic_switch_ignored"]``); the fallback is never a switch. The turn turns a True into the ``notice``.

``record`` holds counts, codes, numbers and hashes only — never the reply text, which can quote the corpus.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import time
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any, cast, get_args

from km.common.config import generate_model
from km.common.degradations.retrieval import interpreter_failed_warning
from km.common.llm import thinking_kwargs
from km.conversation import Interpretation, InterpretationKind, TurnView
from km.conversation.config import conversation_config
from km.retrieval import qlang

__all__ = [
    "KINDS",
    "ROLE",
    "interpret",
    "named_cites",
    "render_messages",
    "response_schema",
    "validate_reply",
]

#: The prompt role (``km.common.prompts.ROLE_DIRS``; file ``prompts/conversation/interpret-v1.md``).
ROLE = "conv_interpret"

#: The interpreter's closed kind set, in the scaffold's order.
KINDS: tuple[str, ...] = get_args(InterpretationKind)

_REPLY_KEYS = (
    "kind",
    "standalone_query",
    "focus_cites",
    "focus_turn",
    "correction",
    "reshape_instruction",
)

#: R-141-21: the optional seventh key. The guided schema REQUIRES it (so the model always emits it); validation
#: tolerates its absence and reads False (degraded-safe: a missing field never spends the retry or degrades).
TOPIC_SWITCH_KEY = "topic_switch"

# ------------------------------------------------------------------------------------------- pre-pass
# Numbers after a keyword: "3", "3, 5", "3 and 5", "3 и 5", "3 y 5", "3和5", "[3]", ranges "1-3" / "1–3";
# "#"/"№"/"№№"/"no." markers (NFKC reads "№" as "No") and a ":" after the keyword allowed.
# A RANGE is expanded when it is ascending and spans at most _MAX_RANGE numbers; any other range reads NOTHING for that
# token (never only its first number: a partial read would put a wrong member into focus_cites, which the model's
# reply cannot remove — INTERP-R1-3).
_MAX_RANGE = 20
_DASH = r"[-‐‑‒–—]"
_NUM = r"\d+(?:\s*" + _DASH + r"\s*\d+)?"
_NUM_LIST = r"\[?" + _NUM + r"\]?(?:\s*(?:,|;|&|and|и|y|和|与|、|及)\s*\[?" + _NUM + r"\]?)*"
_CITE_PATTERNS: tuple[re.Pattern[str], ...] = (
    # [3]  [3, 5]  [3-5]  (a markdown link "[1](http://…)" is not a cite)
    re.compile(r"\[\s*(" + _NUM + r"(?:\s*[,;]\s*" + _NUM + r")*)\s*\](?!\()"),
    # source 3 / sources: 3 and 5 / источник 3 / источнике №3 / источника №№ 3, 4 / fuente 3 / fuentes 3 y 5
    re.compile(
        r"(?<!\w)(?:sources?|источник\w*|fuentes?)\s*:?\s*(?:(?:#|№|no\.?|n\.?º|nº)\s*){0,2}("
        + _NUM_LIST
        + r")",
        re.IGNORECASE,
    ),
    # 来源 3 / 来源3 / 來源[3] (Han has no word boundary: no lookbehind)
    re.compile(r"(?:来源|來源)\s*:?\s*(?:#|第)?\s*(" + _NUM_LIST + r")"),
    # 第3个来源 / 第 3 條來源
    re.compile(r"第\s*(\d+)\s*[个個条條项項]?\s*(?:来源|來源)"),
)
_TOKEN = re.compile(r"(\d+)(?:\s*" + _DASH + r"\s*(\d+))?")


def _token_numbers(lo: str, hi: str | None) -> range:
    a = int(lo)
    if hi is None:
        return range(a, a + 1)
    b = int(hi)
    if a < b and b - a + 1 <= _MAX_RANGE:
        return range(a, b + 1)
    return range(0)


def named_cites(user_text: str) -> tuple[int, ...]:
    """Every source number the user's text names by an en/ru/zh/es form, ascending, deduplicated (DESIGN §6.2).

    NFKC first, so full-width digits and brackets (``［３］``) read as ASCII. An ascending range of at most
    ``_MAX_RANGE`` numbers (``sources 1-3``, ``[3–5]``) expands; any other range reads nothing for that token. NOT filtered against the source table —
    :func:`interpret` does that and records what it drops (a ``[2023]`` year is a "named" number that no table holds).
    """
    text = unicodedata.normalize("NFKC", user_text)
    found: set[int] = set()
    for pat in _CITE_PATTERNS:
        for m in pat.finditer(text):
            for t in _TOKEN.finditer(m.group(1)):
                found.update(_token_numbers(t.group(1), t.group(2)))
    return tuple(sorted(found))


# ------------------------------------------------------------------------------------------- the call
def response_schema(source_numbers: Sequence[int], turn_indices: Sequence[int]) -> dict[str, Any]:
    """The guided-JSON schema: the closed kind set, a non-empty query, cites drawn from the source table and a
    ``focus_turn`` drawn from the visible turns (or null). :func:`validate_reply` re-checks all of it — a grammar that
    did not bind must not be what makes a reply valid."""
    cites: dict[str, Any] = {"type": "array", "items": {"type": "integer"}}
    if source_numbers:
        cites["items"]["enum"] = sorted(set(source_numbers))
    else:
        cites["maxItems"] = 0
    turn: dict[str, Any] = {"type": "integer"}
    if turn_indices:
        turn["enum"] = sorted(set(turn_indices))
    return {
        "type": "object",
        "additionalProperties": False,
        "required": [*_REPLY_KEYS, TOPIC_SWITCH_KEY],
        "properties": {
            "kind": {"type": "string", "enum": list(KINDS)},
            "standalone_query": {"type": "string", "minLength": 1},
            "focus_cites": cites,
            "focus_turn": {"anyOf": [turn, {"type": "null"}]},
            "correction": {"type": "boolean"},
            "reshape_instruction": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            TOPIC_SWITCH_KEY: {"type": "boolean"},
        },
    }


def _extra_body(schema: dict[str, Any]) -> dict[str, Any]:
    """The guided-JSON ``response_format`` and the OI-57 cache bust — a FRESH dict per call. The call site adds
    ``thinking_kwargs(False)`` beside it (pinned by tests/unit/test_thinking_default_pin.py at the call site)."""
    return {
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "km_conv_interpret", "schema": schema, "strict": True},
        },
        "cache": {"no-cache": True},
    }


def _tag_text(s: str | None) -> str:
    """A field spliced into the tag layout, with ``&``, ``<``, ``>`` entity-escaped so user text, earlier questions,
    the last answer or a title cannot forge or close a tag (INTERP-R1-1)."""
    return html.escape((s or "").strip(), quote=False)


def render_messages(
    system_prompt: str,
    *,
    user_text: str,
    turns: Sequence[TurnView],
    sources: Mapping[int, str],
    query_language: str,
) -> list[dict[str, str]]:
    """The call's messages (DESIGN §6.2 input): the last turn's user text + FULL answer, earlier turns as user text +
    standalone query only, the source list (n → title), the new user text and its language. ``turns`` in any order."""
    ordered = sorted(turns, key=lambda t: t.turn_index)
    last, earlier = ordered[-1], ordered[:-1]
    parts: list[str] = ["<earlier_turns>"]
    for t in earlier:
        parts.append(f'<turn index="{t.turn_index}">')
        parts.append(f"<question>{_tag_text(t.user_text)}</question>")
        parts.append(f"<searched>{_tag_text(t.standalone_query)}</searched>")
        parts.append("</turn>")
    parts.append("</earlier_turns>")
    parts.append(f'<last_turn index="{last.turn_index}">')
    parts.append(f"<question>{_tag_text(last.user_text)}</question>")
    answer = _tag_text(last.answer_markdown) or "(no answer was delivered)"
    parts.append(f"<answer>\n{answer}\n</answer>")
    parts.append("</last_turn>")
    parts.append("<sources>")
    parts.extend(f"[{n}] {_tag_text(sources[n])}" for n in sorted(sources))
    parts.append("</sources>")
    parts.append(f"<follow_up>{_tag_text(user_text)}</follow_up>")
    parts.append(f"<language>{query_language}</language>")
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": "\n".join(parts)},
    ]


def _retry_note(reason: str) -> dict[str, str]:
    """The ONE retry's extra user message: the failure CODE only (never the bad reply's text). A ``truncated`` reply
    is also asked to be shorter, since the retry runs at the same budget."""
    shorter = " Keep it short: it was cut off." if reason == "truncated" else ""
    return {
        "role": "user",
        "content": (
            f"Your previous reply could not be used ({reason}). Reply again with only the JSON object, with every "
            f"field: {', '.join((*_REPLY_KEYS, TOPIC_SWITCH_KEY))}.{shorter}"
        ),
    }


# ------------------------------------------------------------------------------------------- validation
_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def validate_reply(text: str) -> tuple[dict[str, Any] | None, str]:
    """``(reply, "")`` with the reply as a dict of the six schema keys and, when the reply carries it, a boolean
    ``topic_switch`` (R-141-21: its ABSENCE is valid and :func:`interpret` reads it as False — degraded-safe), or
    ``(None, code)`` naming why not. A non-boolean ``topic_switch`` is ``schema_invalid``.

    Codes (the warning's ``reason``; :func:`interpret` replaces any of them with ``truncated`` when the reply's
    ``finish_reason`` is ``length``): ``unparseable`` (not one JSON object), ``schema_invalid`` (a missing/extra key
    or a wrong type), ``unknown_kind``, ``empty_query``, ``reshape_without_instruction``. A ``reshape_instruction`` on
    a non-reshape kind is NOT invalid: :func:`interpret` drops it and records that. Cite/turn MEMBERSHIP is not checked
    here either: unknown numbers are dropped (and recorded) rather than spending the retry on them.
    """
    s = text.strip()
    m = _FENCE.match(s)
    if m:
        s = m.group(1)
    try:
        obj = json.loads(s)
    except (json.JSONDecodeError, RecursionError):
        return None, "unparseable"
    if not isinstance(obj, dict):
        return None, "unparseable"
    if not set(_REPLY_KEYS) <= set(obj) <= {*_REPLY_KEYS, TOPIC_SWITCH_KEY}:
        return None, "schema_invalid"
    if TOPIC_SWITCH_KEY in obj and not isinstance(obj[TOPIC_SWITCH_KEY], bool):
        return None, "schema_invalid"
    kind, query, cites = obj["kind"], obj["standalone_query"], obj["focus_cites"]
    turn, instr = obj["focus_turn"], obj["reshape_instruction"]
    if not isinstance(kind, str) or not isinstance(query, str):
        return None, "schema_invalid"
    if not isinstance(cites, list) or not all(_is_int(c) for c in cites):
        return None, "schema_invalid"
    if (turn is not None and not _is_int(turn)) or not isinstance(obj["correction"], bool):
        return None, "schema_invalid"
    if instr is not None and not isinstance(instr, str):
        return None, "schema_invalid"
    if kind not in KINDS:
        return None, "unknown_kind"
    if not query.strip():
        return None, "empty_query"
    if kind == "reshape" and not (instr or "").strip():
        return None, "reshape_without_instruction"
    return obj, ""


# ------------------------------------------------------------------------------------------- the stage
def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _call(
    llm: Any, messages: list[dict[str, str]], *, model: str, max_tokens: int, schema: dict
) -> tuple[str, str]:
    """ONE interpreter call. Every client exception propagates (DESIGN §6.2 [R1-F7])."""
    text, finish_reason, _stop = llm.generate_verbose(
        messages,
        model=model,
        max_tokens=max_tokens,
        temperature=0.0,
        extra_body={**_extra_body(schema), **thinking_kwargs(False)},
        max_retry_tokens=max_tokens,
    )
    return text, str(finish_reason)


def _fallback_query(last: TurnView, user_text: str) -> str:
    """DESIGN §6.2's fallback standalone: the previous standalone query (its user text when it has none) + " " +
    the new user text."""
    prev = (last.standalone_query or "").strip() or (last.user_text or "").strip()
    new = user_text.strip()
    return f"{prev} {new}".strip() if prev else new


def interpret(
    llm: Any,
    cfg: Any,
    *,
    user_text: str,
    turns: Sequence[TurnView],
    sources: Mapping[int, str],
    query_language: str,
) -> Interpretation:
    """Read one follow-up (DESIGN §6.2; API-CONTRACT §4). ``cfg`` is the process ``Config`` (or a raw toml dict):
    the prompt registry, the phase-resolved generation alias and ``[conversation] interpreter_max_tokens`` come from
    it. ``turns`` = the conversation's VISIBLE turns (at least one: the interpreter reads follow-ups only);
    ``sources`` = its source table (global number → title); ``query_language`` = the detected language of
    ``user_text`` (the trace's ``query_language``).

    LLM client exceptions PROPAGATE. Only a received reply that fails :func:`validate_reply` twice degrades.
    """
    if not turns:
        raise ValueError("interpret() reads follow-ups only: the conversation has no visible turn")
    from km.common.prompts import resolve_prompt

    conv = conversation_config(cfg)
    alias = generate_model(cfg)
    rp = resolve_prompt(cfg, ROLE, alias)
    stamp = rp.as_stamp()
    ordered = sorted(turns, key=lambda t: t.turn_index)
    turn_indices = [t.turn_index for t in ordered]
    known = set(sources)
    schema = response_schema(sorted(known), turn_indices)
    messages = render_messages(
        rp.text, user_text=user_text, turns=ordered, sources=sources, query_language=query_language
    )

    named = named_cites(user_text)
    record: dict[str, Any] = {
        "prompt": stamp,
        "version": f"{stamp['role']}-{stamp['id']}",
        "model": alias,
        "max_tokens": conv.interpreter_max_tokens,
        "named_cites": [n for n in named if n in known],
        "named_dropped": [n for n in named if n not in known],
        "calls": [],
    }
    t0 = time.monotonic()
    reply: dict[str, Any] | None = None
    reason = ""
    for attempt in range(2):
        msgs = messages if attempt == 0 else [*messages, _retry_note(reason)]
        text, finish_reason = _call(
            llm, msgs, model=alias, max_tokens=conv.interpreter_max_tokens, schema=schema
        )
        call: dict[str, Any] = {
            "finish_reason": finish_reason,
            "reply_sha256": _sha(text),
            "reply_chars": len(text),
        }
        reply, reason = validate_reply(text)
        if reply is None and finish_reason == "length":
            # The reply was CUT by the budget: a config signal, not a model fault (rule 13; INTERP-R1-2). The retry
            # still runs (DESIGN §6.2 "after one retry"); the code names the budget so the warning does too.
            reason = "truncated"
        call["outcome"] = reason or "ok"
        record["calls"].append(call)
        if reply is not None:
            break
    record["attempts"] = len(record["calls"])
    record["latency_ms"] = round((time.monotonic() - t0) * 1000.0, 1)

    if reply is None:
        standalone = _fallback_query(ordered[-1], user_text)
        warning = interpreter_failed_warning(reason, attempts=record["attempts"])
        record.update(
            degraded=True,
            fallback_reason=reason,
            model_focus_cites=[],
            model_dropped=[],
            warnings=[warning],
            topic_switch=False,
        )
        record["language"] = _language_check(standalone, query_language)
        return Interpretation(
            kind="new_aspect",
            standalone_query=standalone,
            focus_cites=(),
            focus_turn=None,
            correction=False,
            reshape_instruction=None,
            degraded=True,
            record=record,
        )

    model_cites = sorted(set(reply["focus_cites"]))
    record["model_focus_cites"] = [n for n in model_cites if n in known]
    record["model_dropped"] = [n for n in model_cites if n not in known]
    focus = tuple(sorted(set(record["named_cites"]) | set(record["model_focus_cites"])))

    focus_turn = reply["focus_turn"]
    if focus_turn is not None and focus_turn not in turn_indices:
        record["focus_turn_dropped"] = focus_turn
        focus_turn = None

    kind = cast("InterpretationKind", reply["kind"])
    instr = reply["reshape_instruction"]
    if kind != "reshape":
        if instr is not None:
            record["reshape_instruction_ignored"] = True
        instr = None
    else:
        instr = html.unescape(instr).strip()

    # R-141-21: a switch holds only for a new_aspect that is not a correction (a drilldown / reshape is about the
    # conversation by definition; a correction re-scopes the same subject). A dropped true is recorded.
    topic_switch = reply.get(TOPIC_SWITCH_KEY) is True
    if TOPIC_SWITCH_KEY not in reply:
        record["topic_switch_missing"] = True
    if topic_switch and kind != "new_aspect":
        record["topic_switch_ignored"] = "kind"
        topic_switch = False
    elif topic_switch and reply["correction"]:
        record["topic_switch_ignored"] = "correction"
        topic_switch = False
    record["topic_switch"] = topic_switch

    # INTERP-R2-1: fields went to the model entity-escaped (_tag_text); a copied 'AT&amp;T' must reach retrieval as 'AT&T'.
    standalone = html.unescape(reply["standalone_query"]).strip()
    record["degraded"] = False
    record["warnings"] = []
    record["language"] = _language_check(standalone, query_language)
    return Interpretation(
        kind=kind,
        standalone_query=standalone,
        focus_cites=focus,
        focus_turn=focus_turn,
        correction=reply["correction"],
        reshape_instruction=instr,
        degraded=False,
        record=record,
        topic_switch=topic_switch,
    )


def _language_check(standalone: str, query_language: str) -> dict[str, Any]:
    """DESIGN §5.2 [R1-F9]: the standalone query must be in the user text's language. Recorded, never enforced."""
    detected = qlang.detect_query_language(standalone)
    return {"expected": query_language, "standalone": detected, "match": detected == query_language}
