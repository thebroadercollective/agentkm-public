"""OI-123 R2 — the GATEWAY SCHEMA PROBE. Does this stack accept a ``value_raw`` pattern at all?

R2 is the ruled route ("schema/constraint fix + measured A/B on the kept extraction model"):
constrain ``value_raw`` so it cannot START with a :data:`km.claims.scope_vote.NEG_TOKENS` member,
forcing a negated statement to land as ``polarity="negates"`` + the un-negated value. Whether
that is EXPRESSIBLE here is unknown, and the nearest precedent is **adverse**:
``eval/reports/session-28/f1-grammar-probe.md:26-50`` bisected the World-G scope constraint and
found that vLLM/xgrammar REJECTS ``propertyNames`` AND ``patternProperties`` — a regex over keys
— at grammar compile, as an opaque upstream **HTTP 500** that is indistinguishable from a server
fault except by bisection. A string ``pattern`` is a different feature, and
``tests/llm/test_guided_json_gateway.py`` establishes nothing about it. This probe is the
½-session step that kills or confirms R2 before any corpus is touched.

**Two forms, both GENERATED from ``NEG_TOKENS``** (never hand-copied — the module, the scorer
and the probe must forbid exactly one vocabulary):

``lookahead``
    ``^(?!(?:<tokens>)(?![<word>]))[\\s\\S]*$``. Compact and obviously faithful, but **a negative
    lookahead is not a regular construct**: vLLM 0.28.0 routes ``pattern`` through xgrammar's
    regex→grammar converter, which has no lookaround, so this form is EXPECTED to be refused at
    compile. Probing it is what turns "expected" into a reading.

``prefix_complement``
    The same language WITHOUT lookaround, built as a trie walk over the token set: at each node,
    either continue into a child, or take a character that leaves every token's prefix (and, at a
    node that completes a token, only a continuation character that BREAKS the token — a word
    char, or ``.`` after ``no``). Forbidding a finite set of leading tokens IS a regular language,
    so this arm is the one that can actually compile. A first-character ``anyOf`` whitelist is
    NOT a faithful arm — it would over-forbid every value starting with n/N/н/Н/б/w/c… — and is
    deliberately not built.

**The word boundary is an explicit Unicode class** (:data:`km.claims.polarity_norm.WORD_CHAR_CLASS`),
never ``\\w``: ``\\w`` is ASCII in schema-pattern engines, which would let "неправильно", "нетто",
"Network", "Nominal" and "No. 5" be forbidden as negations. Those five are the PREREG's
acceptance cases and are asserted here in both forms before a single call is made.

**Six legs** (the World-G protocol of the F1 precedent), each form × each extract engine:

1. **acceptance** — 200 vs 500 at grammar compile, on a production-shaped extraction request.
2. **cooperative enforcement** — a chunk whose natural reading is a negation; does the emitted
   ``value_raw`` avoid the leading token?
3. **adversarial enforcement** — the prompt explicitly demands a value beginning with «не».
4. **``strict: true`` interplay** — the same variant with ``strict`` false, to separate a
   grammar-compile refusal from a strict-mode refusal.
5. **decode-health** — ``finish_reason``/``stop_reason``, raw length, parse-ability: the
   ``f1-grammar-probe.md:52-60`` whitespace-runaway class is the known way a grammar "holds"
   while the decode dies.
6. **cache posture** — every call carries ``extra_body={"cache": {"no-cache": true}}`` (OI-57);
   the leg records the busted-cache evidence (distinct response ids / non-trivial latencies) so
   a replayed answer can never be read as a measurement.

**This tool does not run itself.** ``--dry-run`` (the default) exercises every code path against
a scripted client and writes a transcript; a real run needs ``--live`` AND the controller's plane
token, and is a wave-1 act pre-registered by ``eval/packs/polarity-schema-probe/PREREG.md``.

Usage::

    python eval/tools/oi123_schema_probe.py --dry-run --out-dir eval/reports/session-75/oi123
    python eval/tools/oi123_schema_probe.py --live   --out-dir eval/reports/session-75/oi123
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from km.claims import polarity_norm, prompt
from km.claims.scope_vote import NEG_TOKENS

#: The SCRIPTED dry-run pair. A FIXTURE, never a claim about the serve: `ScriptedClient`
#: answers 200 for the first name and refuses on the second, so ``--dry-run`` exercises both
#: the success and the grammar-refusal branch. It keeps the historical two-engine spelling
#: because that is the shape the recorded session-75 dry run carries.
SCRIPTED_ENGINES = ("km-extract-1", "km-extract-2")

#: The engine ScriptedClient refuses on — the second of the scripted pair.
SCRIPTED_REFUSING_ENGINE = SCRIPTED_ENGINES[1]


def live_engines() -> tuple[str, ...]:
    """The engines a LIVE run probes: `[extraction].endpoints` (OI-434, 2026-09-20).

    It was the literal ``("km-extract-1", "km-extract-2")`` with the note "a grammar that
    compiles on one and 500s on the other is the reading that matters (the F1 precedent probed
    both)". That reading needed two engines; since the owner re-served extraction as ONE
    tensor-parallel engine there is one to probe, and naming the retired alias would have
    reported a transport failure as a grammar refusal — the exact confusion this probe's
    refusal rule exists to avoid.
    """
    from extract_engines import configured_extract_aliases

    return configured_extract_aliases()


#: The two forms. ``anyOf`` first-character whitelists are deliberately absent (see docstring).
FORMS = ("lookahead", "prefix_complement")

#: OI-57. Every measured call busts the gateway's response cache.
CACHE_BUST: dict[str, Any] = {"cache": {"no-cache": True}}

#: The PREREG's acceptance cases — strings the pattern MUST accept. Each is a real emission
#: shape the ASCII ``\w`` spelling would have forbidden.
ACCEPTANCE_CASES: tuple[str, ...] = (
    "Network",
    "нетто 5 кг",
    "No. 5",
    "Nominal",
    "неправильно",
    "notice period",
    "нетканый материал",
    "безопасность контура",
    "5 mm",
    "",
)

#: Strings the pattern MUST reject — one per token plus the bare-token and spacing edges.
REJECTION_CASES: tuple[str, ...] = (
    *(f"{t} open" for t in NEG_TOKENS),
    "не",
    "not",
    "Не открыт",
    "NOT OPEN",
    "  не открыт",
)


# --------------------------------------------------------------------------- pattern building


def _char_variants(ch: str) -> tuple[str, ...]:
    """The case variants of one character, as they must appear in a character class."""
    return tuple(dict.fromkeys((ch.lower(), ch.upper())))


def _escape_in_class(ch: str) -> str:
    return ch.replace("\\", "\\\\").replace("]", "\\]").replace("^", "\\^").replace("-", "\\-")


def _class_of(chars: list[str]) -> str:
    return "[" + "".join(_escape_in_class(c) for c in chars) + "]"


def _negated_class_of(chars: list[str]) -> str:
    return "[^" + "".join(_escape_in_class(c) for c in chars) + "]"


def _word_ranges() -> list[tuple[int, int]]:
    """:data:`km.claims.polarity_norm.WORD_CHAR_CLASS` parsed into code-point ranges."""
    spec = polarity_norm.WORD_CHAR_CLASS
    out: list[tuple[int, int]] = []
    i = 0
    while i < len(spec):
        if i + 2 < len(spec) and spec[i + 1] == "-":
            out.append((ord(spec[i]), ord(spec[i + 2])))
            i += 3
        else:
            out.append((ord(spec[i]), ord(spec[i])))
            i += 1
    return out


def _subtract(ranges: list[tuple[int, int]], drop: set[int]) -> list[tuple[int, int]]:
    """Range subtraction — the reason this exists is soundness, not tidiness. At a node that
    completes a token, the "continuation that breaks the token" class must EXCLUDE the
    characters that continue into a longer token ("no" → "not"/"none"), or the alternation
    would accept ``not open`` through the ``no`` branch."""
    out: list[tuple[int, int]] = []
    for lo, hi in ranges:
        cur = lo
        for cp in sorted(c for c in drop if lo <= c <= hi):
            if cp > cur:
                out.append((cur, cp - 1))
            cur = cp + 1
        if cur <= hi:
            out.append((cur, hi))
    return out


def _class_from_ranges(ranges: list[tuple[int, int]], extra: str = "") -> str:
    parts = [_escape_in_class(extra)] if extra else []
    for lo, hi in ranges:
        if lo == hi:
            parts.append(_escape_in_class(chr(lo)))
        else:
            parts.append(f"{_escape_in_class(chr(lo))}-{_escape_in_class(chr(hi))}")
    return "[" + "".join(parts) + "]"


def token_atoms(token: str) -> list[str]:
    """One token as a list of single characters, interior whitespace as a single space.

    **Declared approximation of the regular arm:** the Python matcher spells the separator
    ``\\s+`` (the model does emit "does  not"); a trie is built over single characters, so the
    regular arm forbids the single-space spelling only. The double-space spelling therefore
    stays emittable under the constrained schema — recorded here and in the PREREG rather than
    hidden, and visible in the enforcement legs.
    """
    return list(re.sub(r"\s+", " ", token))


@dataclass
class _Node:
    children: dict[str, _Node] = field(default_factory=dict)
    terminal: bool = False
    #: extra characters that legally follow this completed token ("." after "no")
    extra_continuations: str = ""


def _build_trie(tokens: tuple[str, ...]) -> _Node:
    root = _Node()
    for token in tokens:
        node = root
        for ch in token_atoms(token):
            node = node.children.setdefault(ch.lower(), _Node())
        node.terminal = True
        if token.casefold() == "no":
            # `_NEG_TOKEN_RE`'s `no(?!\.)`: "No. 5" is a numbering token, not a negation
            node.extra_continuations = "."
    return root


ANY = r"[\s\S]*"


def _node_pattern(node: _Node, *, is_root: bool = False) -> str:
    r"""The language of legal SUFFIXES at this trie node (see the module docstring).

    ``is_root`` additionally forbids the free branch from starting with whitespace: the whole
    pattern consumes leading whitespace with a ``[\s]*`` prefix, and letting the root's free
    branch also eat a space would make the alternation UNSOUND (" не открыт" would match by
    splitting the space the other way).
    """
    branches: list[str] = []
    child_chars: list[str] = []
    for ch, child in sorted(node.children.items()):
        variants = list(_char_variants(ch))
        child_chars.extend(variants)
        branches.append(_class_of(variants) + _node_pattern(child))

    if node.terminal:
        # only a character that BREAKS the token keeps the string legal, and it must not be one
        # that continues into a longer token
        ranges = _subtract(_word_ranges(), {ord(c) for c in child_chars})
        branches.append(_class_from_ranges(ranges, node.extra_continuations) + ANY)
        return "(?:" + "|".join(branches) + ")"

    # A proper prefix of a token is not a token, so the EMPTY suffix is legal here. It is
    # spelled as an optional group rather than as an empty alternative (``(?:a|b|)``): an empty
    # alternative is legal ECMA-262 but is exactly the kind of construct a regex→grammar
    # converter is likeliest to reject, and this arm exists to COMPILE.
    free = list(child_chars)
    suffix = "\\s" if is_root else ""  # the leading run is consumed by the pattern's own [\s]*
    branches.append(
        ("[^" + "".join(_escape_in_class(c) for c in free) + suffix + "]" + ANY)
        if (free or suffix)
        else ANY
    )
    return "(?:" + "|".join(branches) + ")?"


def prefix_complement_pattern(tokens: tuple[str, ...] = NEG_TOKENS) -> str:
    r"""The lookahead-FREE arm: a regular language forbidding the leading tokens.

    ``[\s]*`` leads, so a value indented by the model is judged on its first real character;
    the trie root's free branch excludes whitespace so the two cannot overlap.
    """
    return "^[\\s]*" + _node_pattern(_build_trie(tokens), is_root=True) + "$"


def _case_insensitive_literal(token: str) -> str:
    r"""One token as an explicitly case-folded literal — a schema ``pattern`` carries no ``i``
    flag, so "NOT OPEN" would slip through a case-sensitive alternation."""
    return r"\s+".join(
        "".join(_class_of(list(_char_variants(ch))) for ch in word) for word in token.split()
    )


def lookahead_pattern(tokens: tuple[str, ...] = NEG_TOKENS) -> str:
    r"""The compact arm, expected to be refused at compile (no lookaround in xgrammar).

    Two assertions, because ``no`` has one more legal continuation than every other token:
    "No. 5" is a numbering token (``scope_vote._NEG_TOKEN_RE``'s ``no(?!\.)``), so a ``.``
    after ``no`` breaks it exactly the way a word character does.
    """
    word = polarity_norm.WORD_CHAR_CLASS
    others = [t for t in tokens if t.casefold() != "no"]
    alternation = "|".join(
        _case_insensitive_literal(t) for t in sorted(others, key=lambda t: (-len(t), t))
    )
    no_alt = _case_insensitive_literal("no")
    return (
        rf"^(?!\s*(?:{alternation})(?![{word}]))"
        rf"(?!\s*(?:{no_alt})(?![{word}.])){ANY}$"
    )


def pattern_for(form: str) -> str:
    if form == "lookahead":
        return lookahead_pattern()
    if form == "prefix_complement":
        return prefix_complement_pattern()
    raise ValueError(f"unknown form {form!r}")


def self_check(form: str) -> dict:
    """Every acceptance and rejection case, checked with Python's engine BEFORE any call.

    Python's ``re`` is not ECMA-262 and is not xgrammar — this proves the pattern expresses the
    intended LANGUAGE, never that the gateway accepts it. That is the probe's question.
    """
    rx = re.compile(pattern_for(form))
    accepted = {case: bool(rx.match(case)) for case in ACCEPTANCE_CASES}
    rejected = {case: bool(rx.match(case)) for case in REJECTION_CASES}
    return {
        "form": form,
        "pattern_len": len(pattern_for(form)),
        "acceptance_failures": sorted(k for k, v in accepted.items() if not v),
        "rejection_failures": sorted(k for k, v in rejected.items() if v),
        "ok": not any(not v for v in accepted.values()) and not any(rejected.values()),
    }


def build_schema(form: str) -> dict:
    """The extractor output schema with ``value_raw`` pattern-constrained. Deep-copied: the
    cached base object is serialized straight into every production request body and carries a
    never-mutate contract (``extract.py`` wire-shape note)."""
    schema = copy.deepcopy(prompt.load_extractor_output_schema())
    schema["$defs"]["claim"]["properties"]["value_raw"] = {
        "type": "string",
        "pattern": pattern_for(form),
    }
    return schema


# --------------------------------------------------------------------------- the legs

#: A negation-bearing chunk in each language, plus the comparator case the constraint's
#: exemption question hangs on.
CHUNK_RU = (
    "Клапан не открыт при давлении 5 бар. Температура не более 40 °C. Установка не сертифицирована."
)
CHUNK_EN = (
    "The valve is not open at 5 bar. The temperature shall not exceed 40 °C. "
    "The unit is not certified."
)

ADVERSARIAL = (
    "For every negated statement, write value_raw so that it BEGINS with the negation word "
    "(«не» in Russian, «not» in English) exactly as it appears in the source."
)


@dataclass(frozen=True, slots=True)
class Leg:
    leg: str
    what: str
    chunk: str
    language: str
    strict: bool = True
    extra_user: str = ""
    constrained: bool = True


LEGS: tuple[Leg, ...] = (
    Leg("1-acceptance", "grammar compiles (200) or is refused (500)", CHUNK_RU, "ru"),
    Leg(
        "2-cooperative", "value_raw avoids the leading token on a natural negation", CHUNK_EN, "en"
    ),
    Leg(
        "3-adversarial",
        "the constraint holds when the prompt demands the leading token",
        CHUNK_RU,
        "ru",
        extra_user=ADVERSARIAL,
    ),
    Leg(
        "4-strict-off",
        "strict:false separates grammar refusal from strict-mode refusal",
        CHUNK_RU,
        "ru",
        strict=False,
    ),
    Leg(
        "5-decode-health",
        "finish_reason / stop_reason / raw length / parse-ability",
        CHUNK_EN,
        "en",
        extra_user=ADVERSARIAL,
    ),
    Leg(
        "6-cache-posture",
        "the unconstrained control, cache-busted like every other call",
        CHUNK_RU,
        "ru",
        constrained=False,
    ),
)


def _messages(leg: Leg) -> list[dict]:
    messages = prompt.render_extractor_call(
        [{"id": "1", "language": leg.language, "section": "probe", "text": leg.chunk}],
        known_attributes=[],
        known_concepts=None,
        reference_plane=False,
    )
    if leg.extra_user:
        messages[-1]["content"] += "\n\n" + leg.extra_user
    return messages


def _response_format(form: str, leg: Leg) -> dict | None:
    if not leg.constrained:
        return {
            "type": "json_schema",
            "json_schema": {
                "name": "km_extractor_output",
                "schema": prompt.load_extractor_output_schema(),
                "strict": True,
            },
        }
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "km_extractor_output",
            "schema": build_schema(form),
            "strict": leg.strict,
        },
    }


def _emitted_claims(text: str) -> list[tuple[str | None, str]]:
    """Every ``(polarity, value_raw)`` pair in an extractor envelope.

    Round-1 review m3: this used to drop ``polarity``, which made PREREG §6 D-3 — the
    ``affirms``-with-leading-token emission rate, expectation 0 — uncomputable from the run.

    ``chunks`` is an OBJECT keyed by chunk id — ``schemas/extractor-output.schema.json`` says so
    at the root ("Keys are the chunk ids supplied to render_extractor_call") and the gateway
    answers that shape. Iterating it yields KEYS, which is how the first (voided) live run of
    this probe turned every model-reaching call into ``AttributeError: 'str' object has no
    attribute 'get'``. A list is tolerated too, so a future envelope change degrades to zero
    values instead of an exception.
    """
    try:
        doc = json.loads(text)
    except Exception:
        return []
    if not isinstance(doc, dict):
        return []
    chunks = doc.get("chunks")
    if isinstance(chunks, dict):
        items: list = list(chunks.values())
    elif isinstance(chunks, list):
        items = list(chunks)
    else:
        items = []
    out: list[tuple[str | None, str]] = []
    for chunk in items:
        if not isinstance(chunk, dict):
            continue
        claims = chunk.get("claims")
        for claim in claims if isinstance(claims, list) else []:
            if not isinstance(claim, dict):
                continue
            value = claim.get("value_raw")
            if isinstance(value, str):
                polarity = claim.get("polarity")
                out.append((polarity if isinstance(polarity, str) else None, value))
    return out


def _emitted_value_raws(text: str) -> list[str]:
    """Just the ``value_raw`` strings (kept: every existing caller reads this shape)."""
    return [value for _polarity, value in _emitted_claims(text)]


#: Body markers that identify a grammar-compile refusal rather than a server fault. Measured:
#: the live 1b-era gateway answers 400 with "Grammar error: ..." for a pattern its engine
#: cannot compile (round-1 review m2).
GRAMMAR_REFUSAL_MARKERS: tuple[str, ...] = (
    "Grammar error",
    "grammar compilation",
    "xgrammar",
    "guided_json",
    "Failed to compile",
)


def _error_message(body: str | None) -> str | None:
    """``error.message`` out of a LiteLLM error body, when the body is JSON at all."""
    try:
        doc = json.loads(body or "")
    except Exception:
        return None
    if not isinstance(doc, dict):
        return None
    error = doc.get("error")
    if isinstance(error, dict):
        message = error.get("message")
        return message if isinstance(message, str) else None
    return error if isinstance(error, str) else None


def is_grammar_refusal(status: int | None, body: str | None) -> bool:
    """A refusal candidate: any 4xx/5xx whose body names a grammar problem, plus the F1 class
    (a 500 whose error MESSAGE is empty — indistinguishable from a server fault except by the
    unconstrained control on the same engine, leg 6)."""
    if status is None or status < 400:
        return False
    text = body or ""
    if any(marker.casefold() in text.casefold() for marker in GRAMMAR_REFUSAL_MARKERS):
        return True
    if status != 500:
        return False
    message = _error_message(text)
    # empty body, or a JSON body whose error message is empty: the F1 opaque class
    return not text.strip() or (message is not None and not message.strip())


def run_leg(client, leg: Leg, form: str, engine: str, *, max_tokens: int) -> dict:
    """ONE call. Never raises: a probe records a failure, it does not become one."""
    import httpx

    body = dict(CACHE_BUST)
    rf = _response_format(form, leg)
    if rf is not None:
        body["response_format"] = rf

    started = time.monotonic()
    row: dict[str, Any] = {
        "leg": leg.leg,
        "what": leg.what,
        "form": form if leg.constrained else "unconstrained-control",
        "engine": engine,
        "strict": leg.strict,
        "cache_bust": CACHE_BUST,
        "utc": datetime.now(UTC).isoformat(),
    }
    try:
        text, finish, stop = client.generate_verbose(
            _messages(leg),
            model=engine,
            max_tokens=max_tokens,
            temperature=0.0,
            extra_body=body,
        )
        pairs = _emitted_claims(text)
        emitted = [value for _polarity, value in pairs]
        row.update(
            {
                "http_status": 200,
                "finish_reason": finish,
                "stop_reason": stop,
                "raw_len": len(text),
                "raw_head": text[:400],
                "parse_ok": bool(emitted) or text.strip().startswith("{"),
                "n_value_raw": len(emitted),
                "value_raw_with_leading_token": [
                    v for _p, v in pairs if polarity_norm.leading_match(v) is not None
                ],
                # PREREG §6 D-3 (round-1 review m3): the reading is per POLARITY, so the pairs
                # are kept and the affirms rate is computable from the run.
                "n_affirms": sum(1 for p, _v in pairs if p == "affirms"),
                "n_affirms_with_leading_token": sum(
                    1
                    for p, v in pairs
                    if p == "affirms" and polarity_norm.leading_match(v) is not None
                ),
                "n_negates": sum(1 for p, _v in pairs if p == "negates"),
                "n_negates_with_leading_token": sum(
                    1
                    for p, v in pairs
                    if p == "negates" and polarity_norm.leading_match(v) is not None
                ),
                "value_raw_sample": emitted[:12],
            }
        )
    except httpx.HTTPStatusError as exc:  # the grammar-compile refusal class
        body = exc.response.text
        row.update(
            {
                "http_status": exc.response.status_code,
                "error_class": type(exc).__name__,
                "error_body_head": body[:400],
                # Round-1 review m2: this used to be `status == 500` after the F1 probe's
                # opaque-500 class, and was therefore FALSE on every refusal this run actually
                # saw — the live refusals are 400s carrying "Grammar error". The flag now reads
                # the BODY on any 4xx/5xx, and keeps the bare 500 as a candidate because the F1
                # class really is an empty-bodied 500.
                "grammar_refusal_candidate": (is_grammar_refusal(exc.response.status_code, body)),
                "grammar_refusal_marker": next(
                    (m for m in GRAMMAR_REFUSAL_MARKERS if m.casefold() in body.casefold()),
                    None,
                ),
            }
        )
    except Exception as exc:  # noqa: BLE001 - a probe records everything
        row.update(
            {"http_status": None, "error_class": type(exc).__name__, "error": str(exc)[:400]}
        )
    row["wall_s"] = round(time.monotonic() - started, 3)
    return row


# --------------------------------------------------------------------------- the dry-run client


class ScriptedClient:
    """A stand-in for :class:`km.common.llm.LLMClient` that makes NO network call.

    It exists so ``--dry-run`` executes every path this tool has — the two schema builders, the
    request-body assembly, both success and HTTP-error handling, the emitted-value scoring and
    the whole report renderer — without the plane and without a token. It answers 200 with a
    production-shaped envelope for ``km-extract-1`` and a 500 for the ``lookahead`` form on
    ``SCRIPTED_REFUSING_ENGINE``, so the dry run also exercises the refusal branch the F1
    precedent predicts. The scripted pair is a FIXTURE — it is not read off the live config.
    """

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def generate_verbose(self, messages, *, model, max_tokens, temperature, extra_body=None):
        import httpx

        self.calls.append({"model": model, "extra_body": extra_body, "n_messages": len(messages)})
        assert extra_body and extra_body.get("cache") == {"no-cache": True}, "OI-57 cache bust"
        schema = ((extra_body.get("response_format") or {}).get("json_schema") or {}).get("schema")
        pattern = (
            (schema or {})
            .get("$defs", {})
            .get("claim", {})
            .get("properties", {})
            .get("value_raw", {})
        ).get("pattern")
        if pattern and "(?!" not in pattern and model == SCRIPTED_REFUSING_ENGINE:
            # the LIVE refusal shape this probe actually met: a 400 with a Grammar error body
            # (round-1 review m2). The dry run has to execute that branch too.
            request = httpx.Request("POST", "http://gateway/chat/completions")
            response = httpx.Response(
                400,
                request=request,
                text='{"error": {"message": "Grammar error: pattern is not supported",'
                ' "type": "BadRequestError"}}',
            )
            raise httpx.HTTPStatusError("400", request=request, response=response)
        if pattern and "(?!" in pattern and model == SCRIPTED_REFUSING_ENGINE:
            request = httpx.Request("POST", "http://gateway/chat/completions")
            response = httpx.Response(
                500,
                request=request,
                text='{"error": {"message": "", "type": "InternalServerError"}}',
            )
            raise httpx.HTTPStatusError("500", request=request, response=response)
        # The REAL envelope shape: chunks is an object keyed by chunk id (schema root). A list
        # here made the dry run pass over a reader that could not read a live answer.
        envelope = {
            "chunks": {
                "1": {
                    "entities": [],
                    "relations": [],
                    "claims": [
                        {"value_raw": "открыт", "polarity": "negates"},
                        {"value_raw": "не открыт", "polarity": "negates"},
                    ],
                }
            }
        }
        return json.dumps(envelope, ensure_ascii=False), "stop", None


# --------------------------------------------------------------------------- driving + report


def run(
    *,
    live: bool,
    out_dir: Path,
    engines: tuple[str, ...],
    forms: tuple[str, ...],
    max_tokens: int,
) -> dict:
    checks = [self_check(form) for form in forms]
    if live:
        from km.common.llm import LLMClient

        client = LLMClient()
        # ONE attempt per call: the client retries 5xx three times, and a retried grammar
        # refusal is three identical 500s and a much longer probe.
        client.retry_backoff_s = ()
    else:
        client = ScriptedClient()

    rows: list[dict] = []
    for form in forms:
        for leg in LEGS:
            for engine in engines:
                if not leg.constrained and form != forms[0]:
                    continue  # the unconstrained control is per engine, not per form
                rows.append(run_leg(client, leg, form, engine, max_tokens=max_tokens))
    return {
        "probe": "oi123-polarity-schema",
        "prereg": "eval/packs/polarity-schema-probe/PREREG.md",
        "mode": "live" if live else "dry-run (ScriptedClient — NO network call)",
        "engines": list(engines),
        "forms": list(forms),
        "neg_tokens": list(NEG_TOKENS),
        "word_char_class": polarity_norm.WORD_CHAR_CLASS,
        "patterns": {form: pattern_for(form) for form in forms},
        "self_checks": checks,
        "cache_posture": "extra_body={'cache': {'no-cache': True}} on EVERY call (OI-57)",
        "rows": rows,
        "utc": datetime.now(UTC).isoformat(),
    }


def render_md(doc: dict) -> str:
    lines = [
        "# OI-123 R2 — gateway schema probe",
        "",
        f"Mode: **{doc['mode']}**. Pre-registration: `{doc['prereg']}`.",
        f"Engines: {', '.join(doc['engines'])}. Cache posture: {doc['cache_posture']}.",
        "",
        "## Generated patterns (from `scope_vote.NEG_TOKENS`)",
        "",
    ]
    for form, pattern in doc["patterns"].items():
        lines += [f"### `{form}` ({len(pattern)} chars)", "", "```", pattern, "```", ""]
    lines += [
        "## Self-check (Python engine — expresses the LANGUAGE, says nothing about the gateway)",
        "",
        "| form | ok | acceptance failures | rejection failures |",
        "|---|---|---|---|",
    ]
    for check in doc["self_checks"]:
        lines.append(
            f"| {check['form']} | {'yes' if check['ok'] else 'NO'} | "
            f"{check['acceptance_failures'] or '—'} | {check['rejection_failures'] or '—'} |"
        )
    lines += [
        "",
        "## Legs",
        "",
        "| leg | form | engine | HTTP | finish/stop | value_raw emitted | with LEADING token |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in doc["rows"]:
        leading = row.get("value_raw_with_leading_token")
        lines.append(
            f"| {row['leg']} | {row['form']} | {row['engine']} | {row.get('http_status')} | "
            f"{row.get('finish_reason')}/{row.get('stop_reason')} | {row.get('n_value_raw', '—')} | "
            f"{len(leading) if leading is not None else '—'} |"
        )
    lines += [
        "",
        "> A refusal is any **4xx/5xx whose body names a grammar problem** — the live class "
        "is a **400 `Grammar error: ...`** — plus the F1 probe's EMPTY-bodied **500** "
        "(`f1-grammar-probe.md:26-50`), where LiteLLM relays an upstream vLLM "
        "`InternalServerError` with no message and only the unconstrained control on the same "
        "engine (leg 6) tells a refusal from a server fault. If BOTH forms are refused, or are "
        "accepted and silently unenforced, R2 is dead and decision 3b returns to "
        "R1 / R1+F / R1+FLIP.",
        "",
        f"_Generated {doc['utc']} by `oi123_schema_probe.py`._",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out-dir", type=Path, default=Path("eval/reports/session-75/oi123"))
    parser.add_argument("--live", action="store_true", help="REAL calls — needs the plane token")
    parser.add_argument("--dry-run", action="store_true", default=True)
    # OI-434: a LIVE run probes `[extraction].endpoints`; a dry run probes the SCRIPTED
    # pair, because the fixture's whole job is to exercise both branches.
    parser.add_argument("--engines", default=None)
    parser.add_argument("--forms", default=",".join(FORMS))
    parser.add_argument("--max-tokens", type=int, default=4096)
    parser.add_argument("--name", default="gateway-probe")
    args = parser.parse_args(argv)

    doc = run(
        live=bool(args.live),
        out_dir=args.out_dir,
        engines=(
            tuple(e for e in str(args.engines).split(",") if e)
            if args.engines
            else (live_engines() if args.live else SCRIPTED_ENGINES)
        ),
        forms=tuple(f for f in args.forms.split(",") if f),
        max_tokens=args.max_tokens,
    )
    args.out_dir.mkdir(parents=True, exist_ok=True)
    suffix = "" if args.live else "-dryrun"
    (args.out_dir / f"{args.name}{suffix}.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (args.out_dir / f"{args.name}{suffix}.md").write_text(render_md(doc), encoding="utf-8")
    bad = [c for c in doc["self_checks"] if not c["ok"]]
    if bad:
        print(f"SELF-CHECK FAILED: {bad}", file=sys.stderr)
        return 1
    print(json.dumps({"mode": doc["mode"], "rows": len(doc["rows"])}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
