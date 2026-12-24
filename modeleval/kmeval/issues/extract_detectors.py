"""The km-extract issue detectors (DESIGN §6): X-JSON, X-TRUNC, X-LOOP, X-UNSUP, X-TRANSL, X-POL, X-SCOPE,
X-XATTR, X-RESCUE, X-EMPTY. They replace the engine's stubs when :func:`ensure_registered` runs (the
extract scorer calls it before it returns its units, so the detectors are live whenever an extract scoring
runs).

Two kinds of input:

- **Call rows** (X-JSON, X-TRUNC, X-LOOP): the run's non-superseded extract-suite calls. The step names are
  the runner's classification (``extract``, ``extract-repair``, ``extract-relations``, ``support-judge``).
- **Unit metrics** the extract scorer writes (:mod:`kmeval.scoring.extract`): per-chunk counts
  (``judge_U``, ``translated_n``, ``pol_double_n``, ``P_scope``, ``empty_flag``) and, on each item's LEAD
  unit only, item-level counters (``item_v2_dropped``, ``item_xattr``). A unit without a key counts 0.

Firing thresholds (count / rate / severity) are the engine's, overridable per pack in
``calibration.issue_thresholds``. Detector-internal parameters are overridable per pack in
``calibration.detector_params[<issue id>]`` (only X-LOOP has any: ``min_period``, ``max_period``,
``min_repeats``, ``min_chars``).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

from kmeval.issues.engine import (
    DetectorContext,
    DetectorFn,
    Hit,
    call_content,
    call_json,
    detector,
    registered,
)

EXTRACT_STEP = "extract"
REPAIR_STEP = "extract-repair"
#: The unit-indexed mode's relation step (one call per batch after the claims passes).
RELATIONS_STEP = "extract-relations"
GENERATION_STEPS = frozenset({EXTRACT_STEP, REPAIR_STEP, RELATIONS_STEP})
SUPPORT_STEP = "support-judge"
REPETITION_STOP = "repetition_detected"

#: X-LOOP n-gram (tandem-repeat) detector defaults: a tail of >= ``min_repeats`` back-to-back copies of
#: one period of ``min_period``..``max_period`` characters, covering >= ``min_chars`` characters.
LOOP_DEFAULTS: dict[str, int] = {"min_period": 8, "max_period": 200, "min_repeats": 8, "min_chars": 400}


# ---------------------------------------------------------------------------------------------- call helpers


def live_calls(ctx_calls: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [c for c in ctx_calls if not c.get("superseded")]


def native_stop_reason(call: Mapping[str, Any]) -> str | None:
    """The serve's native ``stop_reason`` (the ``native_finish`` column, else the response choice)."""
    raw = call.get("native_finish")
    if isinstance(raw, str) and raw:
        try:
            nat = json.loads(raw)
        except ValueError:
            nat = None
        if isinstance(nat, dict):
            sr = cast(dict[str, Any], nat).get("stop_reason")
            if isinstance(sr, str):
                return sr
    try:
        choice = call_json(call, "response")["choices"][0]
    except (KeyError, IndexError, TypeError):
        return None
    if not isinstance(choice, dict):
        return None
    ch = cast(dict[str, Any], choice)
    psf = ch.get("provider_specific_fields")
    sr = ch.get("stop_reason") or (
        cast(dict[str, Any], psf).get("stop_reason") if isinstance(psf, dict) else None
    )
    return sr if isinstance(sr, str) else None


def is_truncated(call: Mapping[str, Any]) -> bool:
    return call.get("finish_reason") == "length"


def is_repetition_abort(call: Mapping[str, Any]) -> bool:
    return call.get("finish_reason") == REPETITION_STOP or native_stop_reason(call) == REPETITION_STOP


def tail_loop(
    text: str,
    min_period: int = LOOP_DEFAULTS["min_period"],
    max_period: int = LOOP_DEFAULTS["max_period"],
    min_repeats: int = LOOP_DEFAULTS["min_repeats"],
    min_chars: int = LOOP_DEFAULTS["min_chars"],
) -> bool:
    """True when the text ENDS in a degenerate tandem repeat (a runaway the serve did not stop): some
    period ``p`` in [min_period, max_period] whose last ``p`` characters repeat back to back at least
    ``min_repeats`` times and over at least ``min_chars`` characters. Whitespace-insensitive."""
    s = "".join(text.split())
    n = len(s)
    for p in range(max(1, min_period), min(max_period, n // max(min_repeats, 1)) + 1):
        unit = s[n - p :]
        k = 1
        while (k + 1) * p <= n and s[n - (k + 1) * p : n - k * p] == unit:
            k += 1
        if k >= min_repeats and k * p >= min_chars:
            return True
    return False


def extract_output_valid(content: str, request: Mapping[str, Any] | None = None) -> bool:
    """Production's verdict on one claims-pass response: ``km.claims.prompt.validate_extractor_output`` (the
    base validator: the pinned snapshot runs flags-off scope enforcement).

    Under the unit-indexed mode the model answers in another shape, which production first TRANSLATES into
    that
    envelope: the ``request``'s own guided schema names the shape and carries the chunk ids and unit keys, and
    km's
    own translator and validator give the verdict (code, not the model, writes the spans: a placeholder stands
    for each unit's text)."""
    from km.claims import unit_extract, unit_extract_xp1
    from km.claims.prompt import ExtractorOutputError, validate_extractor_output

    rf = (request or {}).get("response_format")
    js = rf.get("json_schema") if isinstance(rf, Mapping) else None
    name = js.get("name") if isinstance(js, Mapping) else None
    validate: Callable[[str], Any] = validate_extractor_output
    raw: str | None = content
    if isinstance(js, Mapping) and name in (unit_extract.UNIT_SCHEMA_NAME, unit_extract_xp1.UNIT_SCHEMA_NAME):
        per_chunk = js["schema"]["properties"]["chunks"]["properties"]
        ids = [str(cid) for cid in per_chunk]
        n_units = {
            str(cid): len(set(spec["properties"]) - {"entities", "relations"})
            for cid, spec in per_chunk.items()
        }
        variant = None
        if name == unit_extract_xp1.UNIT_SCHEMA_NAME:
            variant, validate = unit_extract_xp1.VARIANT, unit_extract_xp1.validate_output
        ctx = unit_extract.UnitContext(
            [{"id": cid, "text": "-"} for cid in ids], lambda c: [(0, 1)] * n_units[c["id"]], variant=variant
        )
        raw = unit_extract.translate_answer(content, ids, ctx)
    try:
        validate(raw or "")
    except ExtractorOutputError:
        return False
    return True


def extract_call_valid(call: Mapping[str, Any]) -> bool:
    """:func:`extract_output_valid` on a stored claims-pass call (its response against its own request)."""
    req = call_json(call, "request")
    return extract_output_valid(call_content(call), req if isinstance(req, Mapping) else None)


def support_judge_valid(call: Mapping[str, Any]) -> bool:
    """A support-judge answer is valid iff production's parser (``support_judge.parse_answers``) yields an
    answer for EVERY claim of the call (schema-valid, exactly n items). The claim / line counts are read
    from the request's guided-JSON schema."""
    from km.claims.support_judge import parse_answers

    req = call_json(call, "request")
    try:
        schema = req["response_format"]["json_schema"]["schema"]
        answers = schema["properties"]["answers"]
        n_claims = int(answers["minItems"])
        n_lines = int(answers["items"]["properties"]["line"]["maximum"]) + 1
    except (KeyError, TypeError, ValueError):
        return False
    if call.get("status_code") not in (None, 200) or call.get("error"):
        return False
    got = parse_answers(call_content(call), call.get("finish_reason"), n_claims, n_lines)
    return len(got) == n_claims and all(a.no_answer is None for a in got)


def _params(ctx: DetectorContext, issue_id: str, defaults: Mapping[str, int]) -> dict[str, int]:
    raw = (ctx.manifest.calibration if ctx.manifest else {}).get("detector_params") or {}
    spec = raw.get(issue_id) if isinstance(raw, Mapping) else None
    out = dict(defaults)
    if isinstance(spec, Mapping):
        for k, v in cast(Mapping[str, Any], spec).items():
            if k not in defaults:
                raise ValueError(f"detector_params.{issue_id}: unknown key {k!r}")
            out[k] = int(v)
    return out


def _unit_count(ctx: DetectorContext, key: str) -> list[Hit]:
    hits: list[Hit] = []
    for u in ctx.units:
        v = u.metrics.get(key)
        if isinstance(v, int | float) and not isinstance(v, bool) and v > 0:
            hits.append(Hit(unit_id=u.unit_id, n=int(v)))
    return hits


# ---------------------------------------------------------------------------------------------- detectors


def x_json(ctx: DetectorContext) -> list[Hit]:
    """Schema-invalid AFTER the repair turn: one hit per ``extract-repair`` call whose response fails
    production's validator (the repair-once retry was spent and the batch is lost)."""
    return [
        Hit(item_id=str(c.get("item_id")))
        for c in live_calls(ctx.calls)
        if c.get("step") == REPAIR_STEP and not extract_call_valid(c)
    ]


def x_trunc(ctx: DetectorContext) -> list[Hit]:
    """An extractor generation (first, repair or relation step) that ended on ``length``: one hit per call."""
    return [
        Hit(item_id=str(c.get("item_id")))
        for c in live_calls(ctx.calls)
        if c.get("step") in GENERATION_STEPS and is_truncated(c)
    ]


def x_loop(ctx: DetectorContext) -> list[Hit]:
    """Repetition runaway: the serve's ``stop_reason == repetition_detected``, or (if the serve ignores
    the key) a tail tandem repeat in the content. One hit per call."""
    p = _params(ctx, "X-LOOP", LOOP_DEFAULTS)
    return [
        Hit(item_id=str(c.get("item_id")))
        for c in live_calls(ctx.calls)
        if c.get("step") in GENERATION_STEPS and (is_repetition_abort(c) or tail_loop(call_content(c), **p))
    ]


def x_unsup(ctx: DetectorContext) -> list[Hit]:
    """Unsupported claims: stored claims the judge labelled U (per chunk) plus the claims AgentKM's v2
    support validator dropped (``support_drop.*`` doc counters, per item, pooled over the passes)."""
    return _unit_count(ctx, "judge_U") + _unit_count(ctx, "item_v2_dropped")


def x_transl(ctx: DetectorContext) -> list[Hit]:
    """Stored claims whose entity surface is not verbatim in the chunk AND is in another script than the
    chunk's language (a translated surface)."""
    return _unit_count(ctx, "translated_n")


def x_pol(ctx: DetectorContext) -> list[Hit]:
    """Stored claims with polarity ``negates`` whose value_raw also carries a negation cue (OI-123)."""
    return _unit_count(ctx, "pol_double_n")


def x_scope(ctx: DetectorContext) -> list[Hit]:
    """Stored claims the judge labelled P with reason ``scope`` (OI-144)."""
    return _unit_count(ctx, "P_scope")


def x_xattr(ctx: DetectorContext) -> list[Hit]:
    """Sibling re-attributions (OI-161): the ``sibling_reattributed`` doc counter, per item."""
    return _unit_count(ctx, "item_xattr")


def x_rescue(ctx: DetectorContext) -> list[Hit]:
    """Claims stored only through the candidate's own support judge (``judge.acted``) that the independent
    km-verify judge labelled U or J: the candidate vouching for its own unsupported claims."""
    return _unit_count(ctx, "rescued_bad")


def x_empty(ctx: DetectorContext) -> list[Hit]:
    """A DELIVERED content chunk (gold facts) with zero stored claims, or a delivered empty-expected chunk
    with stored claims (boilerplate over-extraction, OI-76). One hit per chunk."""
    return _unit_count(ctx, "empty_flag")


DETECTORS: dict[str, Callable[[DetectorContext], list[Hit]]] = {
    "X-JSON": x_json,
    "X-TRUNC": x_trunc,
    "X-LOOP": x_loop,
    "X-UNSUP": x_unsup,
    "X-TRANSL": x_transl,
    "X-POL": x_pol,
    "X-SCOPE": x_scope,
    "X-XATTR": x_xattr,
    "X-RESCUE": x_rescue,
    "X-EMPTY": x_empty,
}


def ensure_registered() -> None:
    """Register every extract detector over the engine's stub (idempotent). An id that already carries
    an implemented detector (this one, or another one a test registered) is left alone."""
    reg = registered()
    for iid, fn in DETECTORS.items():
        d = reg.get(iid)
        if d is None or not d.implemented:
            detector(iid)(cast(DetectorFn, fn))


__all__ = [
    "DETECTORS",
    "LOOP_DEFAULTS",
    "ensure_registered",
    "extract_output_valid",
    "is_repetition_abort",
    "is_truncated",
    "live_calls",
    "native_stop_reason",
    "support_judge_valid",
    "tail_loop",
]
