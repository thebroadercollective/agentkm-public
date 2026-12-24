"""A deterministic, realistic OpenAI-compatible stub endpoint for every kmeval end-to-end test.

The stub DECODES each request to pick the response contract. The step is detected by content
(system-prompt text markers plus body shape), never by a sha computed elsewhere, and the answer is
output that km's OWN parsers accept:

* ``extract``        — the extractor envelope ``{"chunks": {"<id>": {entities, relations, claims}}}``
  over the chunk ids in the user message; claims anchored on REAL substrings of each chunk's text
  with chunk-local offsets, ``attribute_hint`` drawn from the per-document enum inside the request's
  ``response_format`` schema; under the unit-indexed mode (production's) the same facts in ITS shape: per
  chunk ``entities`` with ids, ``relations`` and one ``u<k>`` entry per numbered unit, no spans;
* ``relations``      — the unit-indexed mode's relation step: one entity per chunk, no relations;
* ``support_judge``  — ``{"answers": [...]}`` of exactly n items, valid per the request's json_schema;
* ``merge`` / ``verifier`` / ``hypernym`` — a row for each sent id (hypernym adds ``relation``), as the
  request asks for it: a JSON array, or one short line each (:data:`COMPACT_MARKER`);
* ``composer``       — Markdown whose every sentence ends with a resolvable ``[n]``;
* ``map``            — ``- note [n]`` lines, or ``NONE``;
* ``keywords`` / ``translate`` — JSON; ``router`` — one word;
* anything else      — a minimal instance of the request's json_schema when one is sent, else ``OK``.

Same request => same response: no randomness and no clocks in bodies. The only state is the arrival
order, which the ``nth`` fault targeting and ``replicate_disagree`` (a per-body call counter) read by
design.

``GET /v1/models`` (and ``/models``) and the LiteLLM-shaped ``GET /model/info`` serve the identity reads
(km.common.serving: gateway ``/model/info`` -> ``api_base`` + ``/models``).
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import threading
import time
from collections.abc import Iterator
from enum import StrEnum
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# ============================================================================================ public model


class Step(StrEnum):
    EXTRACT = "extract"
    RELATIONS = "relations"
    SUPPORT_JUDGE = "support_judge"
    MERGE = "merge"
    VERIFIER = "verifier"
    HYPERNYM = "hypernym"
    COMPOSER = "composer"
    MAP = "map"
    TITLE = "title"
    KEYWORDS = "keywords"
    TRANSLATE = "translate"
    ROUTER = "router"
    UNKNOWN = "unknown"


class FaultKind(StrEnum):
    INVALID_JSON_THEN_VALID_ON_REPAIR = "invalid_json_then_valid_on_repair"
    LENGTH = "length"
    REPETITION = "repetition"
    THINK_LEAK = "think_leak"
    REASONING_WHEN_DISABLED = "reasoning_when_disabled"
    EMPTY_CONTENT = "empty_content"
    MISSING_FINISH_REASON = "missing_finish_reason"
    HTTP_429 = "http_429"
    HTTP_500 = "http_500"
    TIMEOUT = "timeout"
    UNCITED_THEN_CITED = "uncited_then_cited"
    SHORT_BATCH = "short_batch"
    REPLICATE_DISAGREE = "replicate_disagree"


class Fault(BaseModel):
    """One injected fault.

    A request MATCHES when ``step`` is None or equals the detected step. Among matching requests (in
    arrival order, 1-based), the fault fires on ordinals ``nth .. nth + repeat - 1``; with ``nth`` None
    it fires on every matching request. Some kinds act only where they mean something:
    ``invalid_json_then_valid_on_repair`` never on a repair request (one carrying an assistant turn, or, in
    the unit-indexed mode, the re-send of the messages just answered with invalid JSON),
    ``uncited_then_cited`` only on a composer draft WITHOUT a ``<correction>`` turn, ``short_batch`` /
    ``replicate_disagree`` only on adjudication arrays.
    """

    model_config = ConfigDict(extra="forbid")

    kind: FaultKind
    step: Step | None = None
    nth: int | None = Field(default=None, ge=1)
    repeat: int = Field(default=1, ge=1)
    #: ``timeout``: seconds to sleep before answering (set it above the client's read timeout).
    delay_s: float = Field(default=2.0, ge=0.0)
    #: ``short_batch``: the id dropped (default the last sent); ``replicate_disagree``: the id whose
    #: verdict alternates (default the first sent).
    target_id: str | None = None


FeatureMode = Literal["honor", "reject", "ignore"]


class Features(BaseModel):
    """What the emulated serve does with optional request features (for preflight tests).

    ``reject`` answers HTTP 400 when the feature is present on the request; ``ignore`` accepts it and
    does nothing; ``honor`` acts on it:

    * ``strict_response_format`` — honored: an UNKNOWN-step request with a json_schema gets a minimal
      schema instance (enum probes get the first enum value); ignored: it gets free text. km steps always
      answer their own contract (a real model follows the prompt too).
    * ``repetition_detection`` — honored: a request that asks to ``repeat <word> <N> times`` stops at
      the request's ``min_count`` with ``stop_reason=repetition_detected``; ignored: the whole
      repetition comes back.
    * ``thinking_token_budget`` — honored: reasoning tokens are capped at the budget; ignored: the
      natural :data:`NATURAL_REASONING_TOKENS`.
    * ``thinking_default`` — whether a request with NO ``chat_template_kwargs.enable_thinking`` thinks.
    * ``native_finish_reason`` — expose ``provider_specific_fields`` on every response (the repetition
      fault always does).
    """

    model_config = ConfigDict(extra="forbid")

    strict_response_format: FeatureMode = "honor"
    repetition_detection: FeatureMode = "honor"
    thinking_token_budget: FeatureMode = "honor"
    thinking_default: bool = False
    native_finish_reason: bool = False


class FaultPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    faults: list[Fault] = Field(default_factory=list)
    features: Features = Field(default_factory=Features)


#: Reasoning tokens a thinking request spends when no budget binds it.
NATURAL_REASONING_TOKENS = 512
SERVED_NAME = "stub-model"
GATEWAY_ALIASES = ("km-extract-1", "km-extract-2", "km-generate", "km-adjudication")

# ============================================================================================ step detection

#: Distinctive system-prompt phrases, checked in order (the hypernym/verifier phrases before the merge
#: one). A test pins every phrase against the production prompt it names, so prompt drift fails loudly.
STEP_MARKERS: tuple[tuple[Step, str], ...] = (
    (Step.EXTRACT, "precise technical claim extractor"),
    (Step.RELATIONS, "You extract NO claims here"),
    (Step.SUPPORT_JUDGE, "fully supported by the text of ONE document chunk"),
    (Step.HYPERNYM, "classify the RELATIONSHIP between the two names"),
    (Step.VERIFIER, "re-checking ONE proposed entity merge"),
    (Step.MERGE, "adjudicating ENTITY DUPLICATE pairs"),
    (Step.MAP, "note-taker of a local multilingual engineering knowledge base"),
    (Step.COMPOSER, "answer composer of a local"),
    (Step.TITLE, "You write the title of a conversation"),
    (Step.TRANSLATE, "You translate search keywords"),
    (Step.KEYWORDS, "choose the keywords a full-text search engine"),
    (Step.ROUTER, "You are a query router"),
)

#: The unit-indexed mode's guided-schema names (``unit_extract_xp1``; a test holds them equal).
UNIT_SCHEMA_NAME = "km_xp1_unit_extract"
RELSTEP_SCHEMA_NAME = "km_xp1_relstep"
_RF_NAMES = {
    "km_extractor_output": Step.EXTRACT,
    UNIT_SCHEMA_NAME: Step.EXTRACT,
    RELSTEP_SCHEMA_NAME: Step.RELATIONS,
    "km_support_judge": Step.SUPPORT_JUDGE,
}


def _messages(body: dict) -> list[dict]:
    msgs = body.get("messages")
    return [m for m in msgs if isinstance(m, dict)] if isinstance(msgs, list) else []


def _content(msg: dict) -> str:
    c = msg.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):  # OpenAI content parts
        return "".join(str(p.get("text", "")) for p in c if isinstance(p, dict))
    return ""


def _system(body: dict) -> str:
    return "\n".join(_content(m) for m in _messages(body) if m.get("role") == "system")


def _first_user(body: dict) -> str:
    for m in _messages(body):
        if m.get("role") == "user":
            return _content(m)
    return ""


def _schema(body: dict) -> dict | None:
    rf = body.get("response_format")
    if isinstance(rf, dict) and rf.get("type") == "json_schema":
        js = rf.get("json_schema")
        if isinstance(js, dict) and isinstance(js.get("schema"), dict):
            return js["schema"]
    return None


def _rf_name(body: dict) -> str | None:
    rf = body.get("response_format")
    js = rf.get("json_schema") if isinstance(rf, dict) else None
    return str(js.get("name")) if isinstance(js, dict) and js.get("name") else None


def detect_step(body: dict) -> Step:
    """The step a chat body belongs to, from its content alone."""
    system = _system(body)
    for step, marker in STEP_MARKERS:
        if marker in system:
            return step
    name = _rf_name(body)
    if name in _RF_NAMES:
        return _RF_NAMES[name]
    user = _first_user(body)
    if '<chunk id="' in user:
        return Step.EXTRACT
    return Step.UNKNOWN


def is_repair(body: dict) -> bool:
    """A repair/retry turn carries the model's prior output as an assistant message."""
    return any(m.get("role") == "assistant" for m in _messages(body))


def has_correction(body: dict) -> bool:
    """A composer regeneration: a user turn AFTER the first one carrying ``<correction>``."""
    users = [m for m in _messages(body) if m.get("role") == "user"]
    return any("<correction>" in _content(m) for m in users[1:])


# ============================================================================================ contracts

_WORD_RE = re.compile(r"\w+", re.UNICODE)
_SENTENCE_RE = re.compile(r"[^.!?。！？\n]+[.!?。！？]?")
_EXTRACT_CHUNK_RE = re.compile(
    r'<chunk id="([^"]*)" language="([^"]*)" section="([^"]*)">(.*?)</chunk>', re.DOTALL
)
_UNNEUTRALIZE_RE = re.compile(r"<(/?)\\(chunk)", re.IGNORECASE)
_CITE_BLOCK_RE = re.compile(r'<(chunk|page|fact) cite="(\d+)"[^>]*>\n?(.*?)\n?</\1>', re.DOTALL)
_LEADS = {
    "Russian": "Источник сообщает",
    "Chinese": "来源指出",
    "Spanish": "La fuente indica",
    "German": "Die Quelle besagt",
}


def _sha(data: str | bytes) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def _dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=False)


def _anchors(text: str, limit: int = 2) -> Iterator[tuple[str, int, int]]:
    """Up to ``limit`` sentence-shaped (quote, start, end) spans of ``text`` with >= 3 words."""
    n = 0
    for m in _SENTENCE_RE.finditer(text):
        raw = m.group(0)
        stripped = raw.strip()
        if len(_WORD_RE.findall(stripped)) < 3:
            continue
        start = m.start() + (len(raw) - len(raw.lstrip()))
        yield stripped, start, start + len(stripped)
        n += 1
        if n >= limit:
            return


def _hint_enum(body: dict) -> list[str]:
    schema = _schema(body) or {}
    try:
        enum = schema["$defs"]["claim"]["properties"]["attribute_hint"]["enum"]
    except (KeyError, TypeError):
        return []
    return [str(e) for e in enum] if isinstance(enum, list) else []


_UNIT_SPLIT_RE = re.compile(r"\[\[u(\d+)\]\] ")


def _words(quote: str) -> list[str]:
    return [w for w in _WORD_RE.findall(quote) if len(w) >= 2] or _WORD_RE.findall(quote)


def _unit_entity(eid: str, surface: str) -> dict:
    return {
        "id": eid,
        "surface": surface,
        "kind": "generic",
        "type": None,
        "entity_class": "instance",
        "type_guess": "thing",
    }


def unit_reply(body: dict) -> str:
    """The unit-indexed claims answer: a claim for each of a chunk's first two sentence-shaped units."""
    known = [e for e in _hint_enum(body) if e != "new"]
    chunks: dict[str, dict] = {}
    for m in _EXTRACT_CHUNK_RE.finditer(_first_user(body)):
        parts = _UNIT_SPLIT_RE.split(_UNNEUTRALIZE_RE.sub(r"<\1\2", m.group(4)))
        ids: dict[str, str] = {}
        entries: dict[str, dict] = {}
        n_facts = 0
        for k, text in zip(parts[1::2], parts[2::2], strict=True):
            entries[f"u{k}"] = {"verdict": "none", "claims": []}
            quote = text.strip()
            if n_facts >= 2 or len(_WORD_RE.findall(quote)) < 3:
                continue
            words = _words(quote)
            subject = ids.setdefault(words[0], f"e{len(ids) + 1}")
            entries[f"u{k}"] = {
                "verdict": "fact",
                "claims": [
                    {
                        "subject": subject,
                        "attribute_surface": words[1] if len(words) > 1 else "statement",
                        "attribute_hint": known[n_facts % len(known)] if known else "new",
                        "value_type": "text",
                        "value_raw": quote,
                        "value_norm": None,
                        "modality": "observation",
                        "polarity": "affirms",
                        "scope": {},
                        "source_confidence": "asserted",
                        "extraction_conf": 0.9,
                    }
                ],
            }
            n_facts += 1
        chunks[html.unescape(m.group(1))] = {
            "entities": [_unit_entity(eid, surface) for surface, eid in ids.items()],
            "relations": [],
            **entries,
        }
    return _dump({"chunks": chunks})


def relations_reply(body: dict) -> str:
    """The relation step's answer: each chunk's first word as its one entity, no relations."""
    chunks: dict[str, dict] = {}
    for m in _EXTRACT_CHUNK_RE.finditer(_first_user(body)):
        words = _words(_UNIT_SPLIT_RE.sub(" ", m.group(4)))
        chunks[html.unescape(m.group(1))] = {
            "entities": [_unit_entity("e1", w) for w in words[:1]],
            "relations": [],
        }
    return _dump({"chunks": chunks})


def extractor_reply(body: dict) -> str:
    if _rf_name(body) == UNIT_SCHEMA_NAME:
        return unit_reply(body)
    user = _first_user(body)
    enum = _hint_enum(body)
    known = [e for e in enum if e != "new"]
    chunks: dict[str, dict] = {}
    for m in _EXTRACT_CHUNK_RE.finditer(user):
        cid = html.unescape(m.group(1))
        text = _UNNEUTRALIZE_RE.sub(r"<\1\2", m.group(4))
        entities: list[dict] = []
        claims: list[dict] = []
        seen_entities: set[str] = set()
        for k, (quote, start, end) in enumerate(_anchors(text)):
            words = _words(quote)
            entity = words[0]
            if entity not in seen_entities:
                seen_entities.add(entity)
                entities.append({"surface": entity, "entity_class": "instance", "type_guess": "thing"})
            hint = known[k % len(known)] if known else "new"
            claims.append(
                {
                    "entity_surface": entity,
                    "attribute_surface": words[1] if len(words) > 1 else "statement",
                    "attribute_hint": hint,
                    "value_type": "text",
                    "value_raw": quote,
                    "value_norm": None,
                    "modality": "observation",
                    "polarity": "affirms",
                    "scope": {},
                    "source_confidence": "asserted",
                    "extraction_conf": 0.9,
                    "span": {"quote": quote, "char_start": start, "char_end": end},
                }
            )
        chunks[cid] = {"entities": entities, "relations": [], "claims": claims}
    return _dump({"chunks": chunks})


def support_judge_reply(body: dict) -> str:
    user = _first_user(body)
    schema = _schema(body) or {}
    lines: list[str] = []
    claims: list[dict] = []
    section = None
    for row in user.split("\n"):
        if row == "LINES:":
            section = "lines"
            continue
        if row == "CLAIMS:":
            section = "claims"
            continue
        m = re.match(r"\[(\d+)\] (.*)$", row)
        if not m or section is None:
            continue
        if section == "lines":
            lines.append(m.group(2))
        else:
            try:
                claims.append(json.loads(m.group(2)))
            except ValueError:
                claims.append({})
    try:
        n = int(schema["properties"]["answers"]["minItems"])
    except (KeyError, TypeError, ValueError):
        n = len(claims)
    answers = []
    for j in range(n):
        value = str((claims[j] if j < len(claims) else {}).get("value") or "")
        line = next((i for i, ln in enumerate(lines) if value and value in ln), -1)
        answers.append(
            {
                "claim": j,
                "verdict": "SUPPORTED" if line >= 0 else "UNSUPPORTED",
                "missing": [],
                "line": line,
            }
        )
    return _dump({"answers": answers})


def _adjudication_items(body: dict) -> list[dict]:
    try:
        items = json.loads(_first_user(body))
    except ValueError:
        return []
    if isinstance(items, dict):
        items = [items]
    return (
        [it for it in items if isinstance(it, dict) and it.get("id") is not None]
        if isinstance(items, list)
        else []
    )


def _base_verdict(item: dict) -> str:
    raw = item.get("features")
    feats: dict = raw if isinstance(raw, dict) else {}
    if feats.get("name_equal") or feats.get("translit_variant_hit") or feats.get("identifier_identity"):
        return "merge"
    return "reject"


#: How the link stage asks for short lines and not for JSON (``km.graph.link.asking.COMPACT_MARKER``; a test
#: holds them equal).
COMPACT_MARKER = "ONE LINE per input id"


def adjudication_reply(
    body: dict, step: Step, *, drop_id: str | None = None, flip: tuple[str, int] | None = None
) -> str:
    rows = []
    for it in _adjudication_items(body):
        sid = str(it["id"])
        if drop_id is not None and sid == drop_id:
            continue
        verdict = _base_verdict(it)
        if flip is not None and flip[0] == sid:
            verdict = "merge" if flip[1] % 2 == 0 else "reject"
        row: dict[str, Any] = {"id": sid}
        if step == Step.HYPERNYM:
            row["relation"] = "same" if verdict == "merge" else "different"
        row.update(
            {
                "verdict": verdict,
                "confidence": 0.9,
                "why": "names denote the same thing" if verdict == "merge" else "different referents",
            }
        )
        rows.append(row)
    if COMPACT_MARKER in _system(body):
        fields = ("id", "relation", "verdict", "confidence")
        return "\n".join(" ".join(str(r[k]) for k in fields if k in r) for r in rows)
    return _dump(rows)


def _language_lead(user: str) -> str:
    m = re.search(r"(?:Answer|Write the notes) in (\w+)\.", user)
    return _LEADS.get(m.group(1), "The source states") if m else "The source states"


def _cite_blocks(user: str) -> list[tuple[int, str]]:
    return [(int(m.group(2)), m.group(3)) for m in _CITE_BLOCK_RE.finditer(user)]


def _gist(text: str, n: int = 8) -> str:
    words = _WORD_RE.findall(text)[:n]
    return " ".join(words) if words else "no text"


def composer_reply(body: dict, *, uncited: bool = False) -> str:
    user = _first_user(body)
    lead = _language_lead(user)
    blocks = _cite_blocks(user)[:4]
    if not blocks:
        return "The supplied sources do not answer this question."
    sentences = [f"{lead} {_gist(text)} [{cite}]." for cite, text in blocks]
    if uncited:
        sentences.insert(1, f"{lead} more than the sources say about this topic.")
    return " ".join(sentences)


def map_reply(body: dict) -> str:
    user = _first_user(body)
    blocks = _cite_blocks(user)
    if not blocks:
        return "NONE"
    lead = _language_lead(user)
    return "\n".join(f"- {lead} {_gist(text)} [{cite}]" for cite, text in blocks)


def keywords_reply(body: dict) -> str:
    question = _first_user(body)
    words: list[str] = []
    for w in _WORD_RE.findall(question):
        if len(w) >= 4 and w not in words:
            words.append(w)
    top = sorted(words, key=lambda w: (-len(w), words.index(w)))[:3]
    return _dump({"keywords": [w for w in words if w in top]})


def translate_reply(body: dict) -> str:
    try:
        obj = json.loads(_first_user(body))
    except ValueError:
        return _dump({})
    kws = obj.get("keywords") if isinstance(obj, dict) else None
    targets = obj.get("targets") if isinstance(obj, dict) else None
    if not isinstance(kws, list) or not isinstance(targets, list):
        return _dump({})
    return _dump({str(k): {str(t): f"{k}" for t in targets} for k in kws})


_SYNTHESIS_CUES = (
    "everything",
    "compare",
    "overview",
    "summar",
    "всё",
    "все ",
    "сравн",
    "обзор",
    "比较",
    "概述",
)


def router_reply(body: dict) -> str:
    q = _first_user(body).casefold()
    return "synthesis" if any(c in q for c in _SYNTHESIS_CUES) else "point"


def schema_instance(schema: Any, root: dict | None = None, depth: int = 0) -> Any:
    """A minimal instance of a JSON schema (enum -> first value; required properties only)."""
    root = root if root is not None else (schema if isinstance(schema, dict) else {})
    if not isinstance(schema, dict) or depth > 20:
        return None
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        node: Any = root
        for part in ref[2:].split("/"):
            node = node.get(part, {}) if isinstance(node, dict) else {}
        return schema_instance(node, root, depth + 1)
    if "const" in schema:
        return schema["const"]
    if isinstance(schema.get("enum"), list) and schema["enum"]:
        return schema["enum"][0]
    for key in ("anyOf", "oneOf"):
        if isinstance(schema.get(key), list) and schema[key]:
            return schema_instance(schema[key][0], root, depth + 1)
    typ = schema.get("type")
    if isinstance(typ, list):
        typ = next((t for t in typ if t != "null"), typ[0] if typ else None)
    if typ == "object" or (typ is None and "properties" in schema):
        props = schema.get("properties") or {}
        return {k: schema_instance(props.get(k, {}), root, depth + 1) for k in schema.get("required") or []}
    if typ == "array":
        n = int(schema.get("minItems") or 0)
        return [schema_instance(schema.get("items", {}), root, depth + 1) for _ in range(n)]
    if typ == "string":
        return "x" * int(schema.get("minLength") or 1)
    if typ == "integer":
        return int(schema.get("minimum", 0))
    if typ == "number":
        return float(schema.get("minimum", 0.0))
    if typ == "boolean":
        return False
    return None


_REPEAT_RE = re.compile(r"repeat (?:the word )?[\"']?(\w+)[\"']? (\d+) times", re.IGNORECASE)


# ============================================================================================ server


class _Reply:
    """One HTTP reply under construction."""

    def __init__(self) -> None:
        self.status = 200
        self.content: str | None = ""
        self.reasoning: str | None = None
        self.reasoning_tokens = 0
        self.finish: str | None = "stop"
        self.native: tuple[str, str | None] | None = None
        self.delay_s = 0.0
        self.error: str | None = None


def _counted_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4) if text else 0


class StubServer:
    """The stub endpoint. ``start()`` returns the base URL (``http://127.0.0.1:<port>``); it is also a context
    manager. ``requests`` is every decoded POST body in arrival order (thread-safe; a copy is returned)."""

    def __init__(
        self,
        faults: FaultPlan | None = None,
        root: str = "Stub/Model-1B",
        max_model_len: int = 65535,
        served_name: str = SERVED_NAME,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        self.host, self.port = host, port
        self.plan = faults or FaultPlan()
        self.root = root
        self.max_model_len = max_model_len
        self.served_name = served_name
        self._lock = threading.Lock()
        self._requests: list[dict] = []
        self._steps: list[Step] = []
        self._fault_ordinals: list[int] = [0] * len(self.plan.faults)
        self._body_calls: dict[str, int] = {}
        self._awaiting_repair: set[str] = set()  # unit-indexed messages last answered with invalid JSON
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url = ""

    # ---------------------------------------------------------------------------------------- lifecycle
    def start(self) -> str:
        stub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            disable_nagle_algorithm = True

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
                return

            def do_GET(self) -> None:
                stub._handle_get(self)

            def do_POST(self) -> None:
                stub._handle_post(self)

        httpd = ThreadingHTTPServer((self.host, self.port), Handler)
        httpd.daemon_threads = True
        self._httpd = httpd
        self.base_url = f"http://{self.host}:{httpd.server_address[1]}"
        self._thread = threading.Thread(
            target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, name="kmeval-stub", daemon=True
        )
        self._thread.start()
        return self.base_url

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def __enter__(self) -> StubServer:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()

    @property
    def requests(self) -> list[dict]:
        with self._lock:
            return list(self._requests)

    @property
    def steps(self) -> list[Step]:
        """The detected step of each recorded request, aligned with :attr:`requests`."""
        with self._lock:
            return list(self._steps)

    # ---------------------------------------------------------------------------------------- GET
    def models_body(self) -> dict:
        return {
            "object": "list",
            "data": [
                {
                    "id": self.served_name,
                    "object": "model",
                    "created": 0,
                    "owned_by": "kmeval-stub",
                    "root": self.root,
                    "max_model_len": self.max_model_len,
                }
            ],
        }

    def model_info_body(self) -> dict:
        return {
            "data": [
                {
                    "model_name": alias,
                    "litellm_params": {
                        "model": f"openai/{self.served_name}",
                        "api_base": f"{self.base_url}/v1",
                        "timeout": 1800,
                    },
                    "model_info": {"id": f"stub-{alias}", "max_input_tokens": self.max_model_len},
                }
                for alias in GATEWAY_ALIASES
            ]
        }

    @staticmethod
    def _send(
        h: BaseHTTPRequestHandler, status: int, payload: bytes, ctype: str, extra: dict | None = None
    ) -> None:
        h.send_response(status)
        h.send_header("content-type", ctype)
        h.send_header("content-length", str(len(payload)))
        for k, v in (extra or {}).items():
            h.send_header(k, v)
        h.end_headers()
        h.wfile.write(payload)

    def _handle_get(self, h: BaseHTTPRequestHandler) -> None:
        path = h.path.split("?", 1)[0].rstrip("/")
        if path in ("/v1/models", "/models"):
            body: dict = self.models_body()
        elif path in ("/model/info", "/v1/model/info"):
            body = self.model_info_body()
        elif path in ("/health", "/healthz", "/health/liveliness"):
            body = {"status": "ok"}
        else:
            self._send(h, 404, b'{"error": {"message": "not found"}}', "application/json")
            return
        self._send(h, 200, json.dumps(body).encode(), "application/json")

    # ---------------------------------------------------------------------------------------- POST
    def _handle_post(self, h: BaseHTTPRequestHandler) -> None:
        n = int(h.headers.get("content-length") or 0)
        raw = h.rfile.read(n) if n else b""
        path = h.path.split("?", 1)[0].rstrip("/")
        if not path.endswith("/chat/completions"):
            self._send(h, 404, b'{"error": {"message": "not found"}}', "application/json")
            return
        try:
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError("body is not an object")
        except ValueError as exc:
            self._send(h, 400, _dump({"error": {"message": f"bad json: {exc}"}}).encode(), "application/json")
            return
        step = detect_step(body)
        with self._lock:
            self._requests.append(body)
            self._steps.append(step)
            fired = self._fire(step)
            key = _sha(json.dumps(body, sort_keys=True, ensure_ascii=False))
            call_no = self._body_calls.get(key, 0)
            self._body_calls[key] = call_no + 1
        reply = self._build(body, step, fired, call_no)
        if reply.delay_s:
            time.sleep(reply.delay_s)
        if reply.status != 200:
            extra = {"retry-after": "0"} if reply.status == 429 else None
            err = {"error": {"message": reply.error or "stub error", "code": reply.status}}
            self._send(h, reply.status, _dump(err).encode(), "application/json", extra)
            return
        if body.get("stream"):
            self._send(h, 200, self._sse(body, reply, raw), "text/event-stream")
            return
        self._send(h, 200, _dump(self._completion(body, reply, raw)).encode(), "application/json")

    def _fire(self, step: Step) -> list[Fault]:
        """Faults firing on this request (caller holds the lock)."""
        out = []
        for i, f in enumerate(self.plan.faults):
            if f.step is not None and f.step != step:
                continue
            self._fault_ordinals[i] += 1
            k = self._fault_ordinals[i]
            if f.nth is None or f.nth <= k < f.nth + f.repeat:
                out.append(f)
        return out

    # ---------------------------------------------------------------------------------------- reply logic
    def _thinking(self, body: dict) -> bool:
        ctk = body.get("chat_template_kwargs")
        if isinstance(ctk, dict) and "enable_thinking" in ctk:
            return bool(ctk["enable_thinking"])
        return self.plan.features.thinking_default

    def _reject(self, body: dict) -> str | None:
        feats = self.plan.features
        rf = body.get("response_format")
        strict = (
            isinstance(rf, dict)
            and rf.get("type") == "json_schema"
            and isinstance(rf.get("json_schema"), dict)
            and bool(rf["json_schema"].get("strict"))
        )
        if feats.strict_response_format == "reject" and strict:
            return "strict response_format is not supported"
        if feats.repetition_detection == "reject" and "repetition_detection" in body:
            return "unknown field: repetition_detection"
        if feats.thinking_token_budget == "reject" and "thinking_token_budget" in body:
            return "unknown field: thinking_token_budget"
        return None

    def _base_content(self, body: dict, step: Step, fired: list[Fault], call_no: int) -> tuple[str, _Reply]:
        reply = _Reply()
        kinds = {f.kind for f in fired}
        if step == Step.EXTRACT:
            return extractor_reply(body), reply
        if step == Step.RELATIONS:
            return relations_reply(body), reply
        if step == Step.SUPPORT_JUDGE:
            return support_judge_reply(body), reply
        if step in (Step.MERGE, Step.VERIFIER, Step.HYPERNYM):
            items = [str(it["id"]) for it in _adjudication_items(body)]
            drop = flip = None
            for f in fired:
                if f.kind == FaultKind.SHORT_BATCH and items:
                    drop = f.target_id or items[-1]
                if f.kind == FaultKind.REPLICATE_DISAGREE and items:
                    flip = (f.target_id or items[0], call_no)
            return adjudication_reply(body, step, drop_id=drop, flip=flip), reply
        if step == Step.COMPOSER:
            uncited = FaultKind.UNCITED_THEN_CITED in kinds and not has_correction(body)
            return composer_reply(body, uncited=uncited), reply
        if step == Step.MAP:
            return map_reply(body), reply
        if step == Step.KEYWORDS:
            return keywords_reply(body), reply
        if step == Step.TRANSLATE:
            return translate_reply(body), reply
        if step == Step.ROUTER:
            return router_reply(body), reply
        if step == Step.TITLE:
            return "Stub conversation title", reply
        return self._unknown_content(body, reply), reply

    def _unknown_content(self, body: dict, reply: _Reply) -> str:
        feats = self.plan.features
        user = "\n".join(_content(m) for m in _messages(body) if m.get("role") == "user")
        m = _REPEAT_RE.search(user)
        if m:
            word, count = m.group(1), int(m.group(2))
            rd = body.get("repetition_detection")
            if feats.repetition_detection == "honor" and isinstance(rd, dict):
                min_count = int(rd.get("min_count") or count)
                if min_count < count:
                    reply.finish = "stop"
                    reply.native = ("repetition", "repetition_detected")
                    return " ".join([word] * min_count)
            return " ".join([word] * count)
        schema = _schema(body)
        if schema is not None:
            if feats.strict_response_format == "honor":
                return _dump(schema_instance(schema))
            return "I will answer in free text instead of the requested JSON."
        return "OK"

    def _is_repair(self, body: dict) -> bool:
        """:func:`is_repair`, or the unit-indexed mode's repair: the same messages sent again after an invalid
        answer."""
        if _rf_name(body) != UNIT_SCHEMA_NAME:
            return is_repair(body)
        key = _sha(_dump(_messages(body)))
        with self._lock:
            again = key in self._awaiting_repair
            (self._awaiting_repair.discard if again else self._awaiting_repair.add)(key)
        return again

    def _build(self, body: dict, step: Step, fired: list[Fault], call_no: int) -> _Reply:
        rejected = self._reject(body)
        if rejected:
            r = _Reply()
            r.status, r.error = 400, rejected
            return r
        kinds = {f.kind for f in fired}
        for f in fired:
            if f.kind == FaultKind.TIMEOUT:
                delay = f.delay_s
                break
        else:
            delay = 0.0
        if FaultKind.HTTP_429 in kinds or FaultKind.HTTP_500 in kinds:
            r = _Reply()
            r.status = 429 if FaultKind.HTTP_429 in kinds else 500
            r.error = "rate limited" if r.status == 429 else "internal server error"
            r.delay_s = delay
            return r
        content, reply = self._base_content(body, step, fired, call_no)
        reply.delay_s = delay
        # thinking / reasoning
        thinking = self._thinking(body)
        if thinking or FaultKind.REASONING_WHEN_DISABLED in kinds:
            budget = body.get("thinking_token_budget")
            tokens = NATURAL_REASONING_TOKENS
            if thinking and isinstance(budget, int) and self.plan.features.thinking_token_budget == "honor":
                tokens = min(tokens, max(0, budget))
            reply.reasoning = "Let me think about the request step by step."
            reply.reasoning_tokens = tokens
        # content faults
        if FaultKind.INVALID_JSON_THEN_VALID_ON_REPAIR in kinds and not self._is_repair(body):
            content = content[: max(1, len(content) - 2)] + ",,"
        if FaultKind.LENGTH in kinds:
            content = content[: max(1, len(content) // 2)]
            reply.finish = "length"
        if FaultKind.REPETITION in kinds:
            head = content[: max(1, len(content) // 3)]
            content = head + " the same" * 40
            reply.finish = "stop"
            reply.native = ("repetition", "repetition_detected")
        if FaultKind.THINK_LEAK in kinds:
            content = "<think>\nThe user wants an answer; I will reason first.\n</think>\n\n" + content
        if FaultKind.EMPTY_CONTENT in kinds:
            content = ""
        if FaultKind.MISSING_FINISH_REASON in kinds:
            reply.finish = None
        # max_tokens truncation (only when no fault already decided the finish)
        max_tokens = body.get("max_tokens")
        if (
            isinstance(max_tokens, int)
            and max_tokens > 0
            and reply.finish == "stop"
            and reply.native is None
            and _counted_tokens(content) > max_tokens
        ):
            content = content[: max_tokens * 4]
            reply.finish = "length"
        reply.content = content
        return reply

    # ---------------------------------------------------------------------------------------- wire shapes
    def _usage(self, body: dict, reply: _Reply) -> dict:
        prompt = sum(_counted_tokens(_content(m)) for m in _messages(body)) + 3 * len(_messages(body))
        completion = _counted_tokens(reply.content or "") + reply.reasoning_tokens
        return {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
            "completion_tokens_details": {"reasoning_tokens": reply.reasoning_tokens},
        }

    def _native_fields(self, reply: _Reply) -> dict | None:
        if reply.native is not None:
            return {"native_finish_reason": reply.native[0], "stop_reason": reply.native[1]}
        if self.plan.features.native_finish_reason:
            return {"native_finish_reason": reply.finish, "stop_reason": None}
        return None

    def _completion(self, body: dict, reply: _Reply, raw: bytes) -> dict:
        message: dict[str, Any] = {"role": "assistant", "content": reply.content}
        if reply.reasoning is not None:
            message["reasoning_content"] = reply.reasoning
        choice: dict[str, Any] = {"index": 0, "message": message}
        if reply.finish is not None:
            choice["finish_reason"] = reply.finish
        psf = self._native_fields(reply)
        if psf is not None:
            choice["provider_specific_fields"] = psf
        return {
            "id": "chatcmpl-stub-" + _sha(raw + (reply.content or "").encode())[:24],
            "object": "chat.completion",
            "created": 0,
            "model": body.get("model"),
            "choices": [choice],
            "usage": self._usage(body, reply),
        }

    def _sse(self, body: dict, reply: _Reply, raw: bytes) -> bytes:
        cid = "chatcmpl-stub-" + _sha(raw + (reply.content or "").encode())[:24]
        base = {"id": cid, "object": "chat.completion.chunk", "created": 0, "model": body.get("model")}
        frames: list[dict] = []
        if reply.reasoning is not None:
            frames.append(
                {
                    **base,
                    "choices": [
                        {"index": 0, "delta": {"role": "assistant", "reasoning_content": reply.reasoning}}
                    ],
                }
            )
        text = reply.content or ""
        for i in range(0, len(text), 24):
            frames.append({**base, "choices": [{"index": 0, "delta": {"content": text[i : i + 24]}}]})
        last: dict[str, Any] = {"index": 0, "delta": {}}
        if reply.finish is not None:
            last["finish_reason"] = reply.finish
        psf = self._native_fields(reply)
        if psf is not None:
            last["provider_specific_fields"] = psf
        frames.append({**base, "choices": [last]})
        frames.append({**base, "choices": [], "usage": self._usage(body, reply)})
        out = "".join(f"data: {_dump(f)}\n\n" for f in frames) + "data: [DONE]\n\n"
        return out.encode()


def km_client_for(base_url: str, monkeypatch: Any) -> tuple[Any, Any]:
    """``(LLMClient, Config)`` of the PRODUCTION km client pointed at a stub (test helper).

    ``monkeypatch`` is pytest's: the env is restored after the test. No DB, no dispatcher, no gateway
    ledger (so nothing is written under /srv/km), zero retry backoff.
    """
    from pathlib import Path

    from km.common import gateway_ledger
    from km.common.config import load_config
    from km.common.llm import LLMClient

    monkeypatch.setenv("KM_LLM_BASE_URL", base_url)
    monkeypatch.setenv("KM_LLM_API_KEY", "stub-key")
    monkeypatch.setenv("KM_GATEWAY_LEDGER", "0")
    monkeypatch.delenv("KM_DISPATCH_URL", raising=False)
    monkeypatch.delenv("KM_DATABASE_URL", raising=False)
    gateway_ledger.reset()
    cfg = load_config(env_file=Path("/nonexistent/km-env"))
    llm = LLMClient(cfg)
    llm.retry_backoff_s = (0.0, 0.0)
    return llm, cfg


def post_chat(base_url: str, body: dict, *, timeout_s: float = 10.0) -> tuple[int, bytes]:
    """POST one chat body to a stub (test helper): ``(status, raw response bytes)``."""
    import httpx

    resp = httpx.post(f"{base_url}/v1/chat/completions", json=body, timeout=timeout_s)
    return resp.status_code, resp.content
