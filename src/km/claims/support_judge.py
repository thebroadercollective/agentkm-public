"""OI-603 lane L4 — the residual support JUDGE (PLAN-r5 section 2 S9 / Q8; the judge's own TEST CARD is
``eval/reports/session-131/o3l4/PLAN-r7.txt`` and its PREREG ``eval/packs/support/PREREG-oi603-judge.txt``).

The deterministic validator (:mod:`km.claims.support`) cannot place a TEXT value it does not find word for word
(``NO_READING(value_text | value_text_truncated)``) and stores a value it finds with something unbound as ``PARTIAL``. This
module asks a constrained model, ONE guided-JSON call per chunk group (at most :data:`MAX_CLAIMS_PER_CALL` claims), for an
enum verdict, an enum ``missing`` list and an INTEGER LINE INDEX into the chunk's shown lines — no free text is ever compared
by equality (OI-487). A judge answer can only UPGRADE a judge-eligible verdict, and only through the NON-MODEL post-check on
the pointed line (:func:`postcheck`): the value's numerals whole-token on the line, the entity local, and the polarity rule
(a negating claim needs a cue on the line, or from support-v2.13 an admitted negation-lexicon hit there, the validator's
own ``support.lexical_negation``; a claim that does not negate is REFUSED on any line carrying a cue, read by
:func:`l4_cues`; on a chunk of the five languages of owner ruling R-147-15 only by a cue that governs the fact,
:func:`km.claims.support.governing_cues`). A HARD verdict (``UNSUPPORTED`` value_numeric / value_boolean / entity) never reaches the judge
(:class:`SupportJudgeError`), and ``polarity`` only under ``[extraction].unworded_denials``, where no answer confirms
(:func:`unworded_denial`); ``value_boolean_paraphrase`` and every ``PARTIAL`` missing ``polarity`` are REPORT-ONLY.

``[extraction].support_judge`` (km.toml-only; km.claims.extract reads it): ``off`` (default) never imports this module;
``report`` calls the judge and records its answer in the claim's support record without changing any disposition; ``accept``
applies :func:`apply`'s upgrade. Both non-off modes REFUSE at stage start unless :data:`CARD_PASSED` is True — the judge's
own card is recorded as passed (it is not: the card's pre-tag re-simulation REFUSED on the real labels, NO READING) — OR the
km.toml-only ``[extraction].support_judge_owner_override`` names an OWNER RULING in the code-closed allow-list
:data:`OWNER_OVERRIDE_RULINGS` (R-131-18: "On, fully trusted now", validated on the post-Wave-9 re-ingest). Any other
override value refuses; the override in force is stamped on every judge record and named by the stage-start log line and
the ``claims.support_judge`` status line.

DURABLE TAG (R-131-18): a claim stored through a judge rescue carries ``km.claims.support -> 'judge' ->> 'acted' = 'true'``
(the v2 support record, migration 0056) with the judge record's ``verdict_id``, ``model`` (the alias asked), ``request_unit``
(the gateway-ledger unit of the call), ``job_id`` (the extract job of the pass), ``override`` and ``card_passed``.
``km claims revert-judge-rescues`` reads exactly that marker. ⚠ LIMIT (review r1 MINOR-3): the ENGINE that answered
(the dispatcher's ``x-km-endpoint``) is not on the claim — ``generate_verbose`` returns no headers, and no host-direct
read is added (R-118-26). It is recoverable only from the gateway LEDGER (a JSONL file tree under
``/srv/km/derived/gateway-ledger``, joined on ``job_id`` + ``request_unit``) and only until an operator prune removes
that day's file; both extract engines serve the same weights by ruling, so the alias + JUDGE_VERSION carried here are the
durable identity of a rescue.

Nothing here touches a database. The only model call is :func:`call_chunk`; a transport failure / timeout propagates (a
PLANE failure — the pass fails and the job re-queues, R-122-21/29), never a per-claim drop. A malformed or truncated answer
is a per-claim NO-ANSWER (counted), never parsed or defaulted — including an EMPTY truncated answer, which the client's
D-IMPL-13 path retries once and then raises as :class:`km.common.llm.LLMEmptyAnswer`: :func:`call_chunk` catches exactly that
class and returns "length" for every claim of the call (branch review r1 MINOR-3).

The read timeout is the CLIENT's per-attempt derivation (llm.LLMClient._limits -> km.common.deadline.derive_limits), fed the
judge's token BUDGET (64 + 40 n <= 704) and the dispatcher's full-load rate: with km.toml [llm.deadline] enabled, a budget
below long_tokens (256) or under decode_floor_s (60 s) of decode takes the "short_budget" branch — the caller's fixed value,
the extract stage's own [extraction].llm_read_timeout_s, exactly as the extract batches do. The judge adds no timeout
constant of its own (branch review r1 MINOR-1).

A judge-promoted NO_READING claim stores the pointed line as its span AND its single "value" anchor (no verbatim value test
exists for a paraphrase); its judge record says so with ``"anchor": "line"``. A promoted PARTIAL keeps the validator's own
anchors on that line: ``"anchor": "value"`` (branch review r1 MINOR-2).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from km.claims import support
from km.claims.support import Anchor, SupportResult, SupportView, Verdict
from km.claims.support_folds import DEFAULT_RULES, FoldedText, FoldRules
from km.common.llm import LLMEmptyAnswer, thinking_kwargs

#: The judge's own TEST CARD is NOT recorded as passed: ``support_judge = report | accept`` refuses at stage start
#: (km.claims.extract._require_support_judge) until this is True. Flipping it is a reviewed act after the card's
#: reading (PREREG eval/packs/support/PREREG-oi603-judge.txt), never a build step.
CARD_PASSED: bool = False
#: OI-603 / R-131-18: the km.toml-only key (``[extraction]``, in ADMIN_EDITABLE_EXCLUDE) that lets ``report`` / ``accept``
#: pass the CARD_PASSED refusal, and the CODE-CLOSED set of owner rulings it may name. Absent or "" = no override.
OWNER_OVERRIDE_KEY: str = "support_judge_owner_override"
OWNER_OVERRIDE_RULINGS: frozenset[str] = frozenset({"R-131-18"})
#: The stage-wiring contract this module implements (km.claims.extract checks it before wiring the lever).
STAGE_API: int = 1

PROMPT_PATH = Path(__file__).resolve().parents[3] / "prompts" / "support_judge" / "v1.md"
#: At most this many claims per call (a larger chunk group is split; PLAN-r7 section 1).
MAX_CLAIMS_PER_CALL = 16
#: The per-call output budget: 64 + 40 x claims (<= 704 at 16 claims; j08 "BUDGET max_tokens per call").
MAX_TOKENS_BASE = 64
MAX_TOKENS_PER_CLAIM = 40
#: The judge's verdict enum (a closed set enforced by the response schema AND the parser).
JUDGE_VERDICTS: tuple[str, ...] = ("SUPPORTED", "PARTIAL", "UNSUPPORTED")
#: The judge's missing enum: the validator's PARTIAL vocabulary plus "value".
JUDGE_MISSING: tuple[str, ...] = (*sorted(support.PARTIAL_MISSING), "value")
#: Per-claim NO-ANSWER causes (counted; never parsed or defaulted).
NO_ANSWER_CAUSES: tuple[str, ...] = (
    "length",
    "unparsable",
    "missing_claim",
    "duplicate_claim",
    "bad_verdict",
    "bad_missing",
    "line_out_of_range",
    "no_line",
)
#: Post-check refusal causes (the NON-MODEL mechanism; "" = the line passes).
POSTCHECK_CAUSES: tuple[str, ...] = (
    "line_out_of_range",
    "blank_line",
    "value_numeric_not_on_line",
    "entity_not_local",
    "polarity_negates_no_cue",
    "negation_cue_on_line",
)
#: Why an eligible SUPPORTED answer that passed the post-check still did not upgrade.
UPGRADE_REFUSALS: tuple[str, ...] = ("line_over_span_cap", "revalidate_not_stored")
#: The NO_READING reasons whose judge answer can ACT (value_boolean_paraphrase is report-only).
ACCEPT_NO_READING: frozenset[str] = frozenset({"value_text", "value_text_truncated"})


class SupportJudgeError(RuntimeError):
    """A judge contract breach by the CALLER (a non-eligible verdict handed to the judge, a malformed item) — a code
    defect, never a model answer and never an outage."""


def _prompt_text() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


PROMPT_SHA256: str = hashlib.sha256(_prompt_text().encode("utf-8")).hexdigest()
#: Stamped on every judge record: the module version + the prompt bytes it sent.
JUDGE_VERSION: str = f"support-judge-v1+prompt-{PROMPT_SHA256[:8]}"


def owner_override(value: Any) -> str | None:
    """The ``[extraction].support_judge_owner_override`` value, validated STRICTLY: absent (None) or "" -> None; a string in
    :data:`OWNER_OVERRIDE_RULINGS` -> that ruling id; anything else (another ruling, a typo, a non-string) RAISES
    ``ValueError`` — an override is never guessed, and a mistyped one never silently reads as "no override"."""
    if value is None or value == "":
        return None
    if not isinstance(value, str) or value not in OWNER_OVERRIDE_RULINGS:
        raise ValueError(
            f"[extraction].{OWNER_OVERRIDE_KEY} must be absent, empty or one of "
            f"{sorted(OWNER_OVERRIDE_RULINGS)} (a code-closed list of owner rulings), got {value!r}"
        )
    return value


def verdict_id(view: SupportView, fields: Mapping, answer: JudgeAnswer, model: str | None) -> str:
    """A deterministic 16-hex id of ONE judge verdict: the judge version, the model alias, the chunk view text, the
    claim's fields and the parsed answer (no clock, no randomness)."""
    blob = json.dumps(
        [
            JUDGE_VERSION,
            model,
            hashlib.sha256(view.text.encode("utf-8")).hexdigest(),
            {k: fields.get(k) for k in sorted(fields)},
            answer.verdict,
            list(answer.missing),
            answer.line,
            answer.no_answer,
        ],
        sort_keys=True,
        default=str,
        ensure_ascii=False,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


class JudgeLLM(Protocol):
    """The one model method the judge calls (structurally :class:`km.common.llm.LLMClient`)."""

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


@dataclass(frozen=True)
class JudgeItem:
    """One claim to judge: its caller key, its model fields and its deterministic verdict on this chunk."""

    key: Any
    fields: Mapping
    result: SupportResult


@dataclass(frozen=True)
class JudgeAnswer:
    """The parsed answer for one claim. ``no_answer`` set => the other fields are None / empty."""

    verdict: str | None
    missing: tuple[str, ...]
    line: int | None  # DISPLAY index into display_lines(view); None for -1 / no answer
    no_answer: str | None = None
    #: R-131-18 provenance, set by the stage's pre-pass (``dataclasses.replace``): the gateway-ledger request unit of
    #: the call that produced this answer. None for an answer built anywhere else (the card's stub drive, tests).
    request_unit: str | None = None
    #: R-131-18 review r1 MINOR-3: the km.jobs id of the extract job whose pass made the call (the per-job
    #: ``DispatchContext`` of the client), so ``(job_id, request_unit)`` names the call uniquely. None outside a job.
    job_id: int | None = None


# ------------------------------------------------------------------------------------- eligibility
def accept_eligible(result: SupportResult) -> bool:
    """Whose judge answer can ACT: a PARTIAL not missing polarity, a NO_READING value_text / value_text_truncated."""
    if result.verdict == Verdict.PARTIAL:
        return "polarity" not in result.missing
    return result.verdict == Verdict.NO_READING and result.reason in ACCEPT_NO_READING


def unworded_denial(result: SupportResult) -> bool:
    """support-v2.15 (OI-1255, owner R-147-325): a denying fact refused only because no negation is read. The one HARD
    refusal the judge may be ASKED about (km.claims.extract, ``[extraction].unworded_denials``); no answer confirms it: it
    is never :func:`accept_eligible`; an answer only decides whether the stage keeps the fact as unconfirmed."""
    return result.verdict == Verdict.UNSUPPORTED and result.reason == "polarity"


def _require_eligible(result: SupportResult) -> None:
    if not result.judge_eligible and not unworded_denial(result):
        raise SupportJudgeError(
            f"the judge was handed a non-eligible verdict {result.verdict}/{result.reason!r} (S9: a HARD verdict "
            "is never judged)"
        )


# ----------------------------------------------------------------------------------- the line view
def display_lines(view: SupportView) -> list[int]:
    """The L4 BLANK-LINE RULE: unit indices of the NON-BLANK lines of ``support.lines``, in order. The judge sees
    them renumbered 0..n-1; an answer index maps back through this list, and one outside it is a NO-ANSWER."""
    return [k for k, u in enumerate(view.units) if view.text[u.s : u.e].strip()]


def l4_cues(unit: str | FoldedText, after: str = "", rules: FoldRules = DEFAULT_RULES) -> list[int]:
    """L4's cue reading for the post-check: the start positions of the VALIDATOR's own cue reading
    (:func:`km.claims.support.read_cues`, v2.12, OI-1249): L1's :func:`km.claims.support.neg_cue` minus a cue used as
    NUMBERING (:func:`km.claims.support.numbering_cue`) — a sign the fold spells "no" ("\u2116 5", "N\u00ba 5"), a "no"
    followed by "." and a digit ("No. 5", "No.5", "No. **5**"), by "." and a table-cell pipe ("| No. |"), a "no." that
    ENDS the line when the chunk text right after the line (``after``) starts with a digit (the sentence splitter cuts
    "No. 5" after "No."), and a "No" written with a capital inside a sentence before a number ("Regulation No 5").
    "no data", "no 12", "no 2019 data", "NO 5", a "No 5" that opens a sentence, "no,", a sentence-final "No." stay
    cues (card r4 MINOR-4 / r5 MINOR-2: a small "no" needs the dot). This only SUBTRACTS from L1's reader. ``unit`` is
    the line's FoldedText (the sign and the letter case are read on its source); a folded string alone is read as its
    own source (T2 only, as before v2.12). ``rules`` are the view's fold rules, passed to L1's reader as the verdict
    passes them (R-142-77: an fa view adds its Persian cues)."""
    return [p for p, _ in support.read_cues(unit, rules, after)]


def postcheck(view: SupportView, fields: Mapping, k: int) -> str:
    """The NON-MODEL post-check of unit ``k`` (a ``support.lines`` index): "" when the line passes every hard test,
    else the first failing cause (:data:`POSTCHECK_CAUSES`)."""
    return postcheck_reading(view, fields, k)[0]


def postcheck_reading(view: SupportView, fields: Mapping, k: int) -> tuple[str, str | None]:
    """:func:`postcheck` and what satisfied a NEGATING claim's polarity on the line: ``(cause, polarity_by)``.
    v2.13 (OI-1255, D-2428): a negating claim whose line carries no cue (:func:`l4_cues`) passes on an admitted
    negation-lexicon hit (``support.lexical_negation``, the view's lexicon; the validator's own reader, so the two sides
    read one rule), named by ``polarity_by`` (``<tier>:<lang>:<entry>``); None for every other reading."""
    if not 0 <= k < len(view.units):
        return "line_out_of_range", None
    u = view.units[k]
    if not view.text[u.s : u.e].strip():
        return "blank_line", None
    rules = view.rules
    wb = rules.entity_word_boundary
    f = support._read_fields(fields, rules)
    unit_ft = view.ufold[k]
    unit_f = unit_ft.text
    if f.vnums:
        have = support._text_numerals(unit_ft, rules)
        # the validator's ONE numeral matcher (v2.10, F3): a digit inside an identifier is no occurrence; v2.11 (OI-1239):
        # whether the digit is glued into one is read on the line's SOURCE, never on its fold
        if not all(support._hits(v, have) for v in f.vnums):
            return "value_numeric_not_on_line", None
    para = view.locality(k, 0)
    hdr = " | ".join(view.sub(a, b).text for a, b in u.header_cells) if u.table else ""
    if not f.ent or not (
        support._ent_in(unit_f, f.ent, wb)
        or support._ent_in(para, f.ent, wb)
        or support._ent_in(hdr, f.ent, wb)
        or (support._ent_in(view.section, f.ent, wb) if view.section else None)
    ):
        return "entity_not_local", None
    # v2.12 (OI-1249): the line's source reads the numbering (a sign, a letter case)
    cues = l4_cues(unit_ft, view.text[u.e : u.e + 8], rules)
    if f.pol == "negates" and not cues:
        lx = support.lexical_negation(unit_ft, view.lex, f, rules)
        if lx is None:
            return "polarity_negates_no_cue", None
        return "", lx.by
    if f.pol != "negates" and cues and _affirm_refused(unit_ft, cues, f, rules):
        return "negation_cue_on_line", None
    return "", None


def _affirm_refused(unit: FoldedText, starts: list[int], f: Any, rules: FoldRules) -> bool:
    """Whether the cues on the line (``starts``, :func:`l4_cues`) refuse an AFFIRMING claim: any cue, as before, unless
    the line's rules carry the five languages' narrower refusal (owner R-147-15, option (c)); then only a cue that
    governs the fact (:func:`km.claims.support.governing_cues`) refuses."""
    if not rules.governing_refusal():
        return True
    keep = set(starts)
    spans = [c for c in support.neg_cue(unit.text, rules) if c[0] in keep]
    return bool(support.governing_cues(unit, spans, f, rules))


# ---------------------------------------------------------------------------------- request / parse
def max_tokens_for(n_claims: int) -> int:
    return MAX_TOKENS_BASE + MAX_TOKENS_PER_CLAIM * n_claims


def response_schema(n_claims: int, n_lines: int) -> dict:
    """The guided-JSON schema: one answer per claim, enums for verdict / missing, an integer line in [-1, n_lines)."""
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["answers"],
        "properties": {
            "answers": {
                "type": "array",
                "minItems": n_claims,
                "maxItems": n_claims,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["claim", "verdict", "missing", "line"],
                    "properties": {
                        "claim": {"type": "integer", "enum": list(range(n_claims))},
                        "verdict": {"type": "string", "enum": list(JUDGE_VERDICTS)},
                        "missing": {
                            "type": "array",
                            "items": {"type": "string", "enum": list(JUDGE_MISSING)},
                        },
                        "line": {"type": "integer", "minimum": -1, "maximum": max(n_lines - 1, -1)},
                    },
                },
            }
        },
    }


def _claim_view(fields: Mapping) -> dict:
    scope = fields.get("scope")
    return {
        "entity": str(fields.get("entity_surface") or ""),
        "attribute": str(fields.get("attribute_surface") or ""),
        "value": str(fields.get("value_raw") or ""),
        "value_type": str(fields.get("value_type") or ""),
        "polarity": str(fields.get("polarity") or "affirms"),
        "scope": dict(scope) if isinstance(scope, Mapping) else {},
    }


def render_messages(view: SupportView, section: str, items: Sequence[JudgeItem]) -> list[dict]:
    """The chat messages of one call: the pinned system prompt, then the chunk's SHOWN lines numbered 0..n-1 and the
    claims numbered 0..m-1 (deterministic JSON; the claims' fields verbatim, never the model's quote)."""
    if not 0 < len(items) <= MAX_CLAIMS_PER_CALL:
        raise SupportJudgeError(
            f"a judge call carries 1..{MAX_CLAIMS_PER_CALL} claims, got {len(items)}"
        )
    ln = support.lines(view)
    shown = display_lines(view)
    body = [f"SECTION: {section}" if section else "SECTION: (none)", "LINES:"]
    body += [f"[{i}] {view.text[ln[k][0] : ln[k][1]]}" for i, k in enumerate(shown)]
    body.append("CLAIMS:")
    body += [
        f"[{j}] " + json.dumps(_claim_view(it.fields), ensure_ascii=False, sort_keys=True)
        for j, it in enumerate(items)
    ]
    body.append(
        'Answer as JSON: {"answers": [{"claim": <n>, "verdict": ..., "missing": [...], "line": <n or -1>}]}'
    )
    return [
        {"role": "system", "content": _prompt_text()},
        {"role": "user", "content": "\n".join(body)},
    ]


def _no_answer(cause: str) -> JudgeAnswer:
    return JudgeAnswer(verdict=None, missing=(), line=None, no_answer=cause)


def parse_answers(
    text: str, finish_reason: str | None, n_claims: int, n_lines: int
) -> list[JudgeAnswer]:
    """Parse one call's answer into ``n_claims`` answers (claim order). A truncated call (``finish_reason ==
    "length"``) or an unparsable body is a NO-ANSWER for EVERY claim of the call; a missing / duplicate claim, an
    out-of-enum verdict or missing entry, or an out-of-range line is a NO-ANSWER for THAT claim."""
    if finish_reason == "length":
        return [_no_answer("length")] * n_claims
    try:
        obj = json.loads(text)
    except (TypeError, ValueError):
        return [_no_answer("unparsable")] * n_claims
    rows = obj.get("answers") if isinstance(obj, dict) else None
    if not isinstance(rows, list):
        return [_no_answer("unparsable")] * n_claims
    seen: dict[int, list[dict]] = {}
    for row in rows:
        if isinstance(row, dict):
            c = row.get("claim")
            if isinstance(c, int) and not isinstance(c, bool) and 0 <= c < n_claims:
                seen.setdefault(c, []).append(row)
    out: list[JudgeAnswer] = []
    for j in range(n_claims):
        got = seen.get(j, [])
        if not got:
            out.append(_no_answer("missing_claim"))
            continue
        if len(got) > 1:
            out.append(_no_answer("duplicate_claim"))
            continue
        row = got[0]
        verdict = row.get("verdict")
        if verdict not in JUDGE_VERDICTS:
            out.append(_no_answer("bad_verdict"))
            continue
        missing = row.get("missing", [])
        if not isinstance(missing, list) or any(m not in JUDGE_MISSING for m in missing):
            out.append(_no_answer("bad_missing"))
            continue
        line = row.get("line")
        if not isinstance(line, int) or isinstance(line, bool) or not -1 <= line < n_lines:
            out.append(_no_answer("line_out_of_range"))
            continue
        if line == -1 and verdict != "UNSUPPORTED":
            out.append(_no_answer("no_line"))
            continue
        out.append(
            JudgeAnswer(
                verdict=verdict,
                missing=tuple(sorted(set(missing))),
                line=None if line == -1 else line,
            )
        )
    return out


def extra_body(n_claims: int, n_lines: int) -> dict:
    """The request extras: the guided-JSON response_format and the OI-57 cache bust — a FRESH dict per call. The call
    site (:func:`call_chunk`) adds ``thinking_kwargs(False)`` beside it (a render switch, OI-407; pinned by
    tests/unit/test_thinking_default_pin.py at the call site)."""
    return {
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "km_support_judge",
                "schema": response_schema(n_claims, n_lines),
                "strict": True,
            },
        },
        "cache": {"no-cache": True},
    }


def call_chunk(
    llm: JudgeLLM,
    *,
    model: str,
    view: SupportView,
    section: str,
    items: Sequence[JudgeItem],
    read_timeout_s: float | None,
) -> list[JudgeAnswer]:
    """ONE judge call for up to :data:`MAX_CLAIMS_PER_CALL` claims of one chunk (temperature 0). Every item must be
    judge-eligible (else :class:`SupportJudgeError` before any call). A transport error / timeout PROPAGATES; an empty
    truncated answer (:class:`km.common.llm.LLMEmptyAnswer`) is a "length" NO-ANSWER for every claim of the call."""
    for it in items:
        _require_eligible(it.result)
    n_lines = len(display_lines(view))
    if n_lines == 0:
        return [_no_answer("line_out_of_range")] * len(items)
    try:
        text, finish_reason, _stop = llm.generate_verbose(
            render_messages(view, section, items),
            model=model,
            max_tokens=max_tokens_for(len(items)),
            temperature=0.0,
            extra_body={**extra_body(len(items), n_lines), **thinking_kwargs(False)},
            read_timeout_s=read_timeout_s,
            max_retry_tokens=max_tokens_for(len(items)),
        )
    except LLMEmptyAnswer:
        # an EMPTY truncated answer after the client's one D-IMPL-13 retry: a NO-ANSWER for every claim, never a pass
        # failure (a transport error / timeout is a different class and still propagates)
        return [_no_answer("length")] * len(items)
    return parse_answers(text, finish_reason, len(items), n_lines)


def split_calls(items: Sequence[JudgeItem]) -> list[list[JudgeItem]]:
    """One chunk's items in calls of at most :data:`MAX_CLAIMS_PER_CALL`, order kept."""
    return [
        list(items[i : i + MAX_CLAIMS_PER_CALL]) for i in range(0, len(items), MAX_CLAIMS_PER_CALL)
    ]


# ---------------------------------------------------------------------------------------- dispose
def _upgrade(
    view: SupportView, fields: Mapping, result: SupportResult, k: int
) -> tuple[SupportResult | None, str]:
    """The SUPPORTED result an accepted answer on unit ``k`` stores, or ``(None, refusal)``. NO_READING: the stripped
    line is the span AND the value anchor (the judge read the value there; the deterministic tests passed on it).
    PARTIAL: the validator's own field tests restricted to that line must still store, and keep their span / anchors."""
    if result.verdict == Verdict.NO_READING:
        u = view.units[k]
        span = support._strip(view.text, u.s, u.e)
        if span[1] - span[0] > support.SPAN_CAP:
            return None, "line_over_span_cap"
        support._check_span(view.text, span, span)
        return (
            SupportResult(
                Verdict.SUPPORTED,
                "judge",
                (),
                span,
                (Anchor("value", *span),),
                f"judge:{u.kind}",
                0,
            ),
            "",
        )
    r2 = support.revalidate_on_line(view, fields, k)
    if not r2.stored or r2.span is None:
        return None, "revalidate_not_stored"
    return (
        SupportResult(
            Verdict.SUPPORTED, "judge", (), r2.span, r2.anchors, f"judge:{r2.tier}", r2.n_cand
        ),
        "",
    )


def apply(
    view: SupportView,
    fields: Mapping,
    result: SupportResult,
    answer: JudgeAnswer,
    mode: str,
    *,
    model: str | None = None,
    override: str | None = None,
) -> tuple[SupportResult, dict]:
    """``(final result, judge record)`` for one judged claim. Only a judge SUPPORTED on a shown line that passes the
    post-check, for an ACCEPT-ELIGIBLE verdict, would act; in ``report`` mode nothing changes (``would_act`` records
    what accept would do), in ``accept`` mode the upgraded SUPPORTED result replaces the verdict. A judge PARTIAL or
    UNSUPPORTED never changes anything (a dropped NO_READING stays dropped; a PARTIAL stays advisory)."""
    if mode not in ("report", "accept"):
        raise SupportJudgeError(f"judge mode {mode!r} is not report / accept")
    _require_eligible(result)
    rec: dict = {
        "version": JUDGE_VERSION,
        "mode": mode,
        "from": [str(result.verdict), result.reason],
        "answer": answer.verdict,
        "missing": list(answer.missing),
        "line": answer.line,
        "no_answer": answer.no_answer,
        "post_check": None,
        "would_act": False,
        "acted": False,
        "refused": None,
        "anchor": None,  # "line" (NO_READING: the value anchor IS the line) | "value" (PARTIAL: the validator's anchors)
        # R-131-18 provenance (the durable tag a revert keys on is "acted"; these say which verdict, by what, why allowed)
        "verdict_id": verdict_id(view, fields, answer, model),
        "model": model,
        "request_unit": answer.request_unit,
        "job_id": answer.job_id,
        "override": override,
        "card_passed": CARD_PASSED,
    }
    if answer.no_answer is not None or answer.verdict != "SUPPORTED" or answer.line is None:
        return result, rec
    shown = display_lines(view)
    if not 0 <= answer.line < len(shown):
        rec["post_check"] = "line_out_of_range"
        return result, rec
    k = shown[answer.line]
    pc, polarity_by = postcheck_reading(view, fields, k)
    rec["post_check"] = pc or "pass"
    if polarity_by is not None:  # v2.13: only when a lexicon entry passed the line's polarity
        rec["polarity_by"] = polarity_by
    if pc or not accept_eligible(result):
        return result, rec
    upgraded, refusal = _upgrade(view, fields, result, k)
    if upgraded is None:
        rec["refused"] = refusal
        return result, rec
    rec["would_act"] = True
    rec["anchor"] = "line" if result.verdict == Verdict.NO_READING else "value"
    if mode == "accept":
        rec["acted"] = True
        # v2.10 (OI-1231, F5): the anchor is the judge's line; the filing the validator read stays on the record, so an
        # anchor the judge moved off a filed unit that carries the claim is counted (support_anchor.judge_off_filed)
        return dataclasses.replace(
            upgraded,
            anchor_by="judge_line",
            verdict_by="judge",
            filed=result.filed,
            filed_holds_value=result.filed_holds_value,
            filed_verdict=result.filed_verdict,
            filed_missing=result.filed_missing,
            polarity_by=polarity_by,
        ), rec
    return result, rec
