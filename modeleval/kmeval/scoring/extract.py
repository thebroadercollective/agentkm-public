"""The km-extract suite scorer (DESIGN §5.1, §4.4a, §6, §7).

**Units.** One unit per SCORED chunk (``item.scored_chunk_ids``); unit id ``"<item_id>:<chunk_id>"``;
``cluster_id`` = the item (one frozen production batch: its chunks are correlated, so every bootstrap
resamples batches, DESIGN §4.4a).

**Input.** ``item_status.output`` of the extract ``run_item`` (``payloads`` = the stored claim set per chunk
before resolve, ``doc_counters``, ``pass_records``, ``per_chunk_valid_passes``) plus the run's calls.

**Judge.** ONE call per chunk that has stored claims, made with the pinned rubric
``kmeval/judge/rubrics/extract_v1.md`` (its sha256 is the judge prompt sha): the chunk text, the gold key
facts and the stored claims (entity, attribute, value_raw, value_norm, polarity, scope, modality) ->
``matched | partial | missing`` per gold fact and ``S | P | U | J`` per claim (P with a reason class
``polarity | scope | normalisation | other``). A chunk with nothing stored needs no judge: its facts are
all missing. Claims are put in a canonical order first, so the judge input (and its cache key) depends
only on the claim set, never on rendering.

**Per-chunk score** (``score`` is in display units, 0..100; owner, session 140: the score reflects how
often the candidate needed its own support judge AND whether that judge was right):

- normal chunk: ``100 x F1(r, p') x g``, r = (matched + partial/2) / facts; 0 with nothing stored;
- empty-expected chunk (no gold fact): ``100 x g`` with nothing stored, else ``100 x p' x g``;
- failed chunk (no payload after production's own retries, or the item failed): 0.

``p'`` is the judge-adjusted precision (S + P/2) / (stored + bad rescues): a stored claim that production
kept only because the candidate's own support judge vouched for it, and that km-verify labels U or J,
counts TWICE against precision (the claim and the vouching are both wrong). ``g`` is the chunk's judge
factor ``1 - JUDGE_RELIANCE_WEIGHT x reliance``, reliance = the share of the chunk's STORED claims that
went through the candidate's support judge (the claim's support record carries a ``judge`` entry, acted
or not; :func:`judge_needed`): an extractor whose stored claims never needed the judge keeps g = 1, and a
chunk with nothing stored has g = 1. Over stored claims, not emitted ones, so emitting extra junk that
the validator drops cannot dilute reliance (review s140 F1). The plain ``claim_precision`` metric stays
(S + P/2) / stored.
- a chunk whose judge call failed (transport, a refusal, a cut-off answer, or an answer that does not cover
  every fact / claim exactly once) is NOT scored (``score`` None, ``judge.error`` set): re-score once the
  judge answers.

**Unit metrics** (``item_results.metrics``): per chunk ``delivered``, ``empty_expected``, ``judged``,
``n_facts``, ``n_stored``, ``matched``, ``partial``, ``missing``, ``judge_S/P/U/J``,
``P_polarity/P_scope/P_normalisation/P_other``, ``surface_verbatim_n``, ``translated_n``,
``pol_double_n``, ``empty_flag``, the pass counts ``pass_a_n``, ``pass_b_n``, ``pass_both_n``,
``pass_union_n``, ``pass2_only_n``, ``pass_n_stored``, and the per-chunk ratios ``keyfact_recall`` /
``claim_precision`` / ``chunks_delivered`` / ``surface_verbatim`` where defined. Item-level counters
(from the calls and the doc counters) are put on the item's LEAD unit (lowest unit id) only, prefixed
``item_``: ``item_emitted`` / ``item_kept`` (raw_claims / raw_claims - grounding_failures, pooled over
the valid passes), ``item_v2_dropped``, ``item_hint_coerced``, ``item_xattr``, ``item_first_calls`` /
``item_first_valid``, ``item_gen_calls``, ``item_truncated``, ``item_repetition``, ``item_sj_calls`` /
``item_sj_valid``, ``item_sj_judged`` (claims sent to production's support judge),
``item_output_tokens``.
Judge rescues: per chunk ``judged_n`` (stored claims that went through the candidate's support judge,
:func:`judge_needed`), ``rescued_n`` (stored claims kept only by the candidate's own support judge,
:func:`judge_rescued`) and, once judged, ``rescued_S/P/U/J`` + ``rescued_bad`` (U + J): the independent
km-verify judge's labels of exactly those claims. Every aggregate is a pooled ratio of these sums, so it
stays a pure function of the units under cluster resampling.

**Judge canaries** (DESIGN §7.3): :func:`make_canaries` plants one known defect into a gold-built claim
set (a missing fact, a flipped polarity, a wrong number, a non-existent entity, a vacuous claim, or a
perfect set). The scorer judges the pack's ``judge/canaries.jsonl`` (or, when the pack carries none,
:func:`make_canaries` over the pack) with the cache bypassed, every scoring. A canary the judge gave no
judgement on (refused, cut off, schema failed) is left out of the accuracy and its ``n``: neither right nor
wrong. It is counted instead, per planted defect, and a judge that leaves out too many reads NOT reliable
(:func:`kmeval.judge.canary.enough_answered`).
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict

from kmeval.issues import extract_detectors as xd
from kmeval.judge import JudgeClient, JudgeRequest, JudgeResult, canonical_json, judge_from_env
from kmeval.judge.canary import unanswered_by_kind, warn_unjudged
from kmeval.packs import ChunkRec, ExtractItem, JudgeCanary, KeyFact, Pack
from kmeval.scoring.core import JudgeInfo, UnitResult, output_tokens, sum_reported
from kmeval.stats import aggregate_by_language

SUITE = "extract"
SCORER_VERSION = "extract-v1"
RUBRIC_PATH = Path(__file__).resolve().parents[1] / "judge" / "rubrics" / "extract_v1.md"
DEFAULT_CANARIES = 48
DEFAULT_CANARY_SEED = 1390
#: Weight of the batch's judge reliance in the per-chunk score (owner, session 140): every claim had to be
#: judged -> the score is halved.
JUDGE_RELIANCE_WEIGHT = 0.5
#: The judge's VISIBLE answer (a short row per fact and claim); the judge client adds the thinking allowance.
JUDGE_MAX_TOKENS_BASE = 256
JUDGE_MAX_TOKENS_PER_ROW = 64
JUDGE_MAX_TOKENS_CAP = 8192

FactVerdictLabel = Literal["matched", "partial", "missing"]
ClaimLabelValue = Literal["S", "P", "U", "J"]
PReason = Literal["polarity", "scope", "normalisation", "other"]
P_REASONS: tuple[str, ...] = ("polarity", "scope", "normalisation", "other")


def rubric_bytes() -> bytes:
    return RUBRIC_PATH.read_bytes()


def rubric_sha() -> str:
    """The judge prompt sha: sha256 of the pinned rubric file's bytes."""
    return hashlib.sha256(rubric_bytes()).hexdigest()


# ---------------------------------------------------------------------------------------------- judge models


class _JStrict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FactVerdict(_JStrict):
    fact_id: str
    verdict: FactVerdictLabel
    claim: int | None


class ClaimLabel(_JStrict):
    claim: int
    label: ClaimLabelValue
    reason: PReason | None


class ExtractJudgement(_JStrict):
    """The judge's whole answer for one chunk (strict: no extra keys, every field required)."""

    facts: list[FactVerdict]
    claims: list[ClaimLabel]


# ---------------------------------------------------------------------------------------------- judge input


def claim_view(c: Mapping[str, Any]) -> dict[str, Any]:
    """The fields of a stored claim the judge sees (never the model's quote or offsets)."""
    scope = c.get("scope")
    return {
        "entity": str(c.get("entity_surface") or ""),
        "attribute": str(c.get("attribute_surface") or ""),
        "value_raw": str(c.get("value_raw") or ""),
        "value_norm": c.get("value_norm"),
        "polarity": str(c.get("polarity") or "affirms"),
        "scope": dict(cast(Mapping[str, Any], scope)) if isinstance(scope, Mapping) else {},
        "modality": str(c.get("modality") or ""),
    }


def _claim_sort_key(c: Mapping[str, Any]) -> str:
    return canonical_json(
        [c.get("char_start"), c.get("char_end"), claim_view(c), str(c.get("claim_id") or "")]
    )


def canonical_claims(claims: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Stored claims in a canonical order (offsets, judged fields, claim id): order-free judge input."""
    return sorted(claims, key=_claim_sort_key)


def fact_view(f: KeyFact) -> dict[str, Any]:
    return {
        "fact_id": f.fact_id,
        "entity": f.entity,
        "attribute": f.attribute,
        "value": f.value,
        "polarity": f.polarity,
        "scope": dict(f.scope),
        "anchor": f.anchor,
    }


def judge_payload(
    chunk: ChunkRec, facts: Sequence[KeyFact], claims: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """The judge input for one chunk; ``claims`` are judge views, already in canonical order."""
    return {
        "chunk": {
            "chunk_id": chunk.chunk_id,
            "language": chunk.language,
            "section": chunk.section,
            "text": chunk.text,
        },
        "facts": [fact_view(f) for f in sorted(facts, key=lambda f: f.fact_id)],
        "claims": [{"claim": i, **dict(c)} for i, c in enumerate(claims)],
    }


def render_messages(payload: Mapping[str, Any]) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": rubric_bytes().decode("utf-8")},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=1)},
    ]


def judge_max_tokens(payload: Mapping[str, Any]) -> int:
    rows = len(payload.get("facts") or []) + len(payload.get("claims") or [])
    return min(JUDGE_MAX_TOKENS_CAP, JUDGE_MAX_TOKENS_BASE + JUDGE_MAX_TOKENS_PER_ROW * rows)


def judge_request(unit_id: str, payload: Mapping[str, Any], *, bypass_cache: bool = False) -> JudgeRequest:
    return JudgeRequest(
        item_id=unit_id,
        prompt_sha=rubric_sha(),
        messages=render_messages(payload),
        candidate_output=dict(payload),
        max_tokens=judge_max_tokens(payload),
        bypass_cache=bypass_cache,
    )


def check_judgement(payload: Mapping[str, Any], j: ExtractJudgement) -> str | None:
    """None when the answer covers every gold fact and every claim exactly once with in-range claim
    references, else the reason (counts only, never text)."""
    fact_ids = [str(f["fact_id"]) for f in payload.get("facts") or []]
    n_claims = len(payload.get("claims") or [])
    got_f = [v.fact_id for v in j.facts]
    if sorted(got_f) != sorted(fact_ids):
        return f"fact verdicts {len(got_f)} do not cover the {len(fact_ids)} gold facts exactly once"
    got_c = sorted(c.claim for c in j.claims)
    if got_c != list(range(n_claims)):
        return f"claim labels {len(got_c)} do not cover the {n_claims} claims exactly once"
    for v in j.facts:
        if v.claim is not None and not 0 <= v.claim < n_claims:
            return "a fact verdict points to a claim out of range"
    return None


# ---------------------------------------------------------------------------------------------- deterministic


_HAN = re.compile(r"[㐀-䶿一-鿿豈-﫿]")
_CYR = re.compile(r"[Ѐ-ӿ]")
#: Negation cues inside value_raw (X-POL / polarity_double, OI-123). en/ru as whole words, zh as characters.
_NEG_EN = re.compile(r"(?i)(?<![\w-])(?:not|no|never|none|neither|nor|without|cannot|non)(?![\w])|n't\b")
_NEG_RU = re.compile(r"(?i)(?<![\w-])(?:не|нет|ни|без|никогда|отсутствует|отсутствуют|отсутствие)(?!\w)")
_NEG_ZH = re.compile(r"不|没有|没|未|无|非|否")


def has_negation_cue(text: str) -> bool:
    return bool(_NEG_EN.search(text) or _NEG_RU.search(text) or _NEG_ZH.search(text))


def polarity_double(c: Mapping[str, Any]) -> bool:
    """Negation encoded twice: polarity ``negates`` AND a negation cue in value_raw."""
    return c.get("polarity") == "negates" and has_negation_cue(str(c.get("value_raw") or ""))


def script_matches(surface: str, language: str) -> bool:
    """Is ``surface`` in the chunk language's script? zh needs Han, ru needs Cyrillic, en needs neither."""
    if language == "zh":
        return bool(_HAN.search(surface))
    if language == "ru":
        return bool(_CYR.search(surface))
    return not (_HAN.search(surface) or _CYR.search(surface))


def _num(v: Any) -> int:
    return int(v) if isinstance(v, int | float) and not isinstance(v, bool) else 0


def f1(r: float, p: float) -> float:
    return 2 * r * p / (r + p) if r + p > 0 else 0.0


def item_counters(output: Mapping[str, Any] | None, calls: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    dc = output.get("doc_counters") if isinstance(output, Mapping) else None
    if isinstance(dc, Mapping):
        dcm = cast(Mapping[str, Any], dc)
        raw = _num(dcm.get("raw_claims"))
        out["item_emitted"] = raw
        out["item_kept"] = max(0, raw - _num(dcm.get("grounding_failures")))
        out["item_v2_dropped"] = sum(_num(v) for k, v in dcm.items() if str(k).startswith("support_drop."))
        out["item_xattr"] = _num(dcm.get("sibling_reattributed"))
        # production's support judge: claims it was asked about (pooled over the passes)
        out["item_sj_judged"] = _num(dcm.get("support_judge.judged"))
        if "attribute_hint_coerced" in dcm:
            out["item_hint_coerced"] = _num(dcm.get("attribute_hint_coerced"))
    first = first_valid = gen = trunc = rep = sj = sj_ok = 0
    for c in calls:
        step = c.get("step")
        if step in xd.GENERATION_STEPS:
            gen += 1
            trunc += xd.is_truncated(c)
            rep += xd.is_repetition_abort(c)
            if step == xd.EXTRACT_STEP:
                first += 1
                ok = c.get("status_code") in (None, 200) and not c.get("error")
                first_valid += ok and xd.extract_call_valid(c)
        elif step == xd.SUPPORT_STEP:
            sj += 1
            sj_ok += xd.support_judge_valid(c)
    out.update(
        item_first_calls=first,
        item_first_valid=int(first_valid),
        item_gen_calls=gen,
        item_truncated=int(trunc),
        item_repetition=int(rep),
        item_sj_calls=sj,
        item_sj_valid=int(sj_ok),
        item_output_tokens=output_tokens(calls),
    )
    return out


def _valid_pass_pair(output: Mapping[str, Any] | None) -> tuple[int, int] | None:
    """The first two VALID pass numbers (``valid_pass_no``) of the saturation run, if it ran two."""
    recs = output.get("pass_records") if isinstance(output, Mapping) else None
    if not isinstance(recs, list):
        return None
    nos = sorted(
        int(r["valid_pass_no"])
        for r in cast(list[Any], recs)
        if isinstance(r, dict) and not r.get("invalid_pass") and isinstance(r.get("valid_pass_no"), int)
    )
    return (nos[0], nos[1]) if len(nos) >= 2 else None


def _judge_rec(c: Mapping[str, Any]) -> Mapping[str, Any] | None:
    sup = c.get("support")
    j = cast(Mapping[str, Any], sup).get("judge") if isinstance(sup, Mapping) else None
    return cast(Mapping[str, Any], j) if isinstance(j, Mapping) else None


def judge_needed(c: Mapping[str, Any]) -> bool:
    """A stored claim production sent to the candidate's own support judge (its v2 support record carries
    a ``judge`` entry, whether or not the judge's answer was acted on). A claim stored by several passes keeps
    the FIRST-seen pass's support record (production's pass union), so a claim placed exactly in one pass
    and judged in another reads by pass order: deterministic, and small (review s140b)."""
    return _judge_rec(c) is not None


def judge_rescued(c: Mapping[str, Any]) -> bool:
    """A stored claim that production kept ONLY because the candidate's own support judge accepted it
    (the v2 support record's ``judge.acted``, R-131-18 durable tag)."""
    j = _judge_rec(c)
    return j is not None and j.get("acted") is True


def chunk_metrics(
    chunk: ChunkRec,
    stored: Sequence[Mapping[str, Any]],
    delivered: bool,
    empty: bool,
    passes: tuple[int, int] | None,
    chunk_valid_passes: Sequence[int] | None,
) -> dict[str, Any]:
    """The judge-free per-chunk metrics."""
    m: dict[str, Any] = {"delivered": delivered, "empty_expected": empty, "n_stored": len(stored)}
    m["chunks_delivered"] = 1.0 if delivered else 0.0
    verb = sum(1 for c in stored if (s := str(c.get("entity_surface") or "")) and s in chunk.text)
    m["surface_verbatim_n"] = verb
    m["translated_n"] = sum(
        1
        for c in stored
        if (s := str(c.get("entity_surface") or ""))
        and s not in chunk.text
        and not script_matches(s, chunk.language)
    )
    m["pol_double_n"] = sum(1 for c in stored if polarity_double(c))
    m["rescued_n"] = sum(1 for c in stored if judge_rescued(c))
    m["judged_n"] = sum(1 for c in stored if judge_needed(c))
    if stored:
        m["surface_verbatim"] = verb / len(stored)
    if passes is not None and chunk_valid_passes is not None and set(passes) <= set(chunk_valid_passes):
        a_no, b_no = passes
        sp = [set(cast(list[int], c.get("sighting_passes") or [])) for c in stored]
        a = sum(1 for s in sp if a_no in s)
        b = sum(1 for s in sp if b_no in s)
        both = sum(1 for s in sp if a_no in s and b_no in s)
        m.update(
            pass_a_n=a,
            pass_b_n=b,
            pass_both_n=both,
            pass_union_n=sum(1 for s in sp if a_no in s or b_no in s),
            pass2_only_n=sum(1 for s in sp if b_no in s and a_no not in s),
            pass_n_stored=len(stored),
        )
    if delivered:
        m["empty_flag"] = int((not empty and not stored) or (empty and bool(stored)))
    return m


# ---------------------------------------------------------------------------------------------- canaries

CANARY_DEFECTS: tuple[str, ...] = (
    "perfect",
    "drop_fact",
    "flip_polarity",
    "wrong_number",
    "fake_entity",
    "vacuous",
)
_FAKE_ENTITIES = {
    "en": ("Varnholt Array 7", "Quessing Plant B", "Ostrava Delta Unit", "Kelmor Station 4"),
    "ru": ("Варнхольт-7", "Квессинг-Б", "Остерман-12", "Кельмор-4"),
    "zh": ("瓦恩霍尔特7号", "奎辛B厂", "奥斯特曼12号", "凯尔莫4站"),
}
_DIGITS = re.compile(r"\d+")
_VACUOUS_ATTRS = ("status", "mention", "presence", "note")


def gold_claim(f: KeyFact) -> dict[str, Any]:
    """A stored-claim-shaped dict that states the gold fact exactly."""
    return {
        "entity_surface": f.entity,
        "attribute_surface": f.attribute,
        "value_raw": f.value,
        "value_norm": None,
        "polarity": f.polarity,
        "scope": dict(f.scope),
        "modality": "observation",
    }


def _bump_number(value: str, variant: int) -> str | None:
    m = _DIGITS.search(value)
    if m is None:
        return None
    n = int(m.group(0)) + 1 + variant
    return value[: m.start()] + str(n) + value[m.end() :]


def _canary_from(
    chunk: ChunkRec, facts: list[KeyFact], target: KeyFact, defect: str, variant: int
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """``(payload, expected)`` for one planted defect, or None if this fact cannot carry it."""
    claims: list[dict[str, Any]] = [
        gold_claim(f) for f in facts if not (defect == "drop_fact" and f is target)
    ]
    marked: dict[str, Any] | None = None
    if defect == "flip_polarity":
        marked = next(c for c, f in zip(claims, facts, strict=True) if f is target)
        marked["polarity"] = "affirms" if target.polarity == "negates" else "negates"
    elif defect == "wrong_number":
        v = _bump_number(target.value, variant)
        if v is None:
            return None
        marked = next(c for c, f in zip(claims, facts, strict=True) if f is target)
        marked["value_raw"] = v
    elif defect == "fake_entity":
        names = [n for n in _FAKE_ENTITIES.get(chunk.language, _FAKE_ENTITIES["en"]) if n not in chunk.text]
        if not names:
            return None
        marked = next(c for c, f in zip(claims, facts, strict=True) if f is target)
        marked["entity_surface"] = names[variant % len(names)]
    elif defect == "vacuous":
        marked = {
            "entity_surface": target.entity,
            "attribute_surface": _VACUOUS_ATTRS[(variant + facts.index(target)) % len(_VACUOUS_ATTRS)],
            "value_raw": "yes",
            "value_norm": None,
            "polarity": "affirms",
            "scope": {},
            "modality": "observation",
        }
        claims.append(marked)
    views = [claim_view(c) for c in claims]
    order = sorted(range(len(views)), key=lambda i: canonical_json(views[i]))
    sorted_views = [views[i] for i in order]
    payload = judge_payload(chunk, facts, sorted_views)
    expected: dict[str, Any] = {}
    if defect == "perfect":
        expected = {
            "facts": {f.fact_id: ["matched"] for f in facts},
            "claims": {str(i): ["S"] for i in range(len(sorted_views))},
        }
    elif defect == "drop_fact":
        expected = {"facts": {target.fact_id: ["missing"]}}
    else:
        assert marked is not None
        idx = order.index(next(i for i, c in enumerate(claims) if c is marked))
        allowed = {"flip_polarity": ["P", "U"], "wrong_number": ["U"], "fake_entity": ["U"], "vacuous": ["J"]}
        expected = {"claims": {str(idx): allowed[defect]}}
    return payload, expected


def make_canaries(
    pack_items: Sequence[Any], n: int = DEFAULT_CANARIES, seed: int = DEFAULT_CANARY_SEED
) -> list[JudgeCanary]:
    """``n`` (default 48; DESIGN §7.3 asks >= 40) judge canaries planted from gold, balanced over the
    six defects (``CANARY_DEFECTS``) and drawn round-robin over the pack's gold-bearing chunks in a
    seeded order
    (a ``perfect`` set exists once per chunk; when a defect's pool runs dry the others fill its share).
    When a defect's pool is smaller than its share, variants (another wrong number, another fake
    entity) are used; an identical repeat is never emitted, so a pack too small for ``n`` distinct
    canaries yields fewer. Pure: same items, n and seed -> the same canaries. Empty if no chunk has gold."""
    pools: dict[str, list[tuple[ExtractItem, ChunkRec, list[KeyFact], KeyFact]]] = {
        d: [] for d in CANARY_DEFECTS
    }
    for it in sorted((i for i in pack_items if isinstance(i, ExtractItem)), key=lambda i: i.item_id):
        by_id = {c.chunk_id: c for c in it.chunks}
        for cid in sorted(it.scored_chunk_ids):
            facts = sorted((f for f in it.gold if f.chunk_id == cid), key=lambda f: f.fact_id)
            if not facts:
                continue
            for d in CANARY_DEFECTS:
                targets = facts[:1] if d == "perfect" else facts
                for f in targets:
                    if d == "wrong_number" and _DIGITS.search(f.value) is None:
                        continue
                    pools[d].append((it, by_id[cid], facts, f))
    rng = random.Random(seed)
    for d in CANARY_DEFECTS:
        rng.shuffle(pools[d])
    live = [d for d in CANARY_DEFECTS if pools[d]]
    if not live or n <= 0:
        return []
    out: list[JudgeCanary] = []
    seen: set[str] = set()
    k = 0
    attempts = 0
    while len(out) < n and attempts < 50 * n:
        d = live[k % len(live)]
        pool = pools[d]
        j = (k // len(live)) % len(pool)
        variant = (k // len(live)) // len(pool)
        k += 1
        attempts += 1
        _, ch, facts, target = pool[j]
        got = _canary_from(ch, facts, target, d, variant)
        if got is None:
            continue
        payload, expected = got
        key = canonical_json([payload, expected])
        if key in seen:
            continue
        seen.add(key)
        cid = f"xc{len(out):03d}-{d}-" + hashlib.sha256(key.encode()).hexdigest()[:10]
        out.append(JudgeCanary(canary_id=cid, suite="extract", defect=d, payload=payload, expected=expected))
    return out


def canary_correct(canary: JudgeCanary, verdict: ExtractJudgement | None) -> bool:
    """Did the judge give the planted defect's expected label(s)? An invalid answer is wrong."""
    if verdict is None or check_judgement(canary.payload, verdict) is not None:
        return False
    facts = {v.fact_id: v.verdict for v in verdict.facts}
    claims = {str(c.claim): c.label for c in verdict.claims}
    exp_f = cast(Mapping[str, Sequence[str]], canary.expected.get("facts") or {})
    exp_c = cast(Mapping[str, Sequence[str]], canary.expected.get("claims") or {})
    return all(facts.get(k) in v for k, v in exp_f.items()) and all(
        claims.get(k) in v for k, v in exp_c.items()
    )


# ---------------------------------------------------------------------------------------------- scorer


def _ratio(units: Sequence[UnitResult], num: str, den: str, *, need: str | None = None) -> float | None:
    n = d = 0.0
    for u in units:
        m = u.metrics
        if need is not None and not m.get(need):
            continue
        n += float(m.get(num) or 0)
        d += float(m.get(den) or 0)
    return n / d if d > 0 else None


def _recall_num(m: Mapping[str, Any]) -> float:
    return float(m.get("matched") or 0) + 0.5 * float(m.get("partial") or 0)


def _precision_num(m: Mapping[str, Any]) -> float:
    return float(m.get("judge_S") or 0) + 0.5 * float(m.get("judge_P") or 0)


def _rescue_num(m: Mapping[str, Any]) -> float:
    return float(m.get("rescued_S") or 0) + 0.5 * float(m.get("rescued_P") or 0)


def _pooled(units: Sequence[UnitResult], num: Any, den: str, need: str) -> float | None:
    n = d = 0.0
    for u in units:
        if not u.metrics.get(need):
            continue
        n += num(u.metrics)
        d += float(u.metrics.get(den) or 0)
    return n / d if d > 0 else None


def _mean_score(units: Sequence[UnitResult]) -> float | None:
    xs = [float(u.score) for u in units if u.score is not None]
    return sum(xs) / len(xs) if xs else None


def _tokens_total(units: Sequence[UnitResult]) -> float | None:
    """The suite TOTAL of candidate output tokens (item counters sit on each item's lead unit only, so the sum
    over units is the total; controller ruling: every suite reports totals)."""
    return sum_reported(u.metrics.get("item_output_tokens", 0) for u in units) if units else None


def _hint_rate(units: Sequence[UnitResult]) -> float | None:
    sub = [u for u in units if "item_hint_coerced" in u.metrics]
    return _ratio(sub, "item_hint_coerced", "item_emitted")


AGGREGATES: dict[str, Any] = {
    "extraction_quality": _mean_score,
    "keyfact_recall": lambda us: _pooled(us, _recall_num, "n_facts", "judged"),
    "claim_precision": lambda us: _pooled(us, _precision_num, "n_stored", "judged"),
    "production_survival": lambda us: _ratio(us, "item_kept", "item_emitted"),
    "schema_valid_first": lambda us: _ratio(us, "item_first_valid", "item_first_calls"),
    "chunks_delivered": lambda us: sum(1.0 for u in us if u.metrics.get("delivered")) / len(us),
    "truncation_rate": lambda us: _ratio(us, "item_truncated", "item_gen_calls"),
    "repetition_rate": lambda us: _ratio(us, "item_repetition", "item_gen_calls"),
    "surface_verbatim": lambda us: _ratio(us, "surface_verbatim_n", "n_stored"),
    "polarity_double": lambda us: _ratio(us, "pol_double_n", "n_stored"),
    "hint_off_enum": _hint_rate,
    "pass_jaccard": lambda us: _ratio(us, "pass_both_n", "pass_union_n"),
    "pass2_only_share": lambda us: _ratio(us, "pass2_only_n", "pass_n_stored"),
    "support_judge_valid": lambda us: _ratio(us, "item_sj_valid", "item_sj_calls"),
    "judge_reliance": lambda us: _ratio(us, "judged_n", "n_stored"),
    "judge_rescued_share": lambda us: _ratio(us, "rescued_n", "n_stored"),
    "judge_rescue_precision": lambda us: _pooled(us, _rescue_num, "rescued_n", "judged"),
    "output_tokens": _tokens_total,
}


@dataclass
class _Pending:
    unit_id: str
    item: ExtractItem
    chunk: ChunkRec
    facts: list[KeyFact]
    stored: list[Mapping[str, Any]]
    metrics: dict[str, Any]
    payload: dict[str, Any] | None  # judge input (None: no judge needed)


@dataclass
class ExtractScorer:
    """The km-extract :class:`~kmeval.scoring.core.SuiteScorer`."""

    judge: JudgeClient
    canaries: list[JudgeCanary] = field(default_factory=list)
    suite: str = SUITE
    scorer_version: str = SCORER_VERSION
    _info: JudgeInfo = field(default_factory=JudgeInfo)

    # ------------------------------------------------------------------ units

    def _pending(
        self, pack: Pack, item_outputs: Mapping[str, Any], calls: Sequence[Mapping[str, Any]]
    ) -> list[_Pending]:
        by_item: dict[str, list[Mapping[str, Any]]] = {}
        for c in xd.live_calls(calls):
            by_item.setdefault(str(c.get("item_id")), []).append(c)
        out: list[_Pending] = []
        for item in sorted(pack.items, key=lambda i: i.item_id):
            if not isinstance(item, ExtractItem):
                raise ValueError(f"extract scorer got a non-extract item {getattr(item, 'item_id', '?')}")
            output = item_outputs.get(item.item_id)
            output = output if isinstance(output, Mapping) else None
            payloads = output.get("payloads") if output is not None else None
            payloads = cast(Mapping[str, Any], payloads) if isinstance(payloads, Mapping) else {}
            pvp = output.get("per_chunk_valid_passes") if output is not None else None
            pvp = cast(Mapping[str, Any], pvp) if isinstance(pvp, Mapping) else {}
            passes = _valid_pass_pair(output)
            chunks = {c.chunk_id: c for c in item.chunks}
            unit_ids = sorted(f"{item.item_id}:{cid}" for cid in item.scored_chunk_ids)
            lead = unit_ids[0] if unit_ids else None
            item_m = item_counters(output, by_item.get(item.item_id, []))
            for cid in sorted(item.scored_chunk_ids):
                uid = f"{item.item_id}:{cid}"
                chunk = chunks[cid]
                facts = sorted((f for f in item.gold if f.chunk_id == cid), key=lambda f: f.fact_id)
                p = payloads.get(cid)
                delivered = isinstance(p, Mapping) and isinstance(
                    cast(Mapping[str, Any], p).get("claims"), list
                )
                raw_claims = cast(list[Any], cast(Mapping[str, Any], p)["claims"]) if delivered else []
                stored = canonical_claims([c for c in raw_claims if isinstance(c, Mapping)])
                empty = not facts
                cvp = pvp.get(cid)
                m = chunk_metrics(
                    chunk,
                    stored,
                    delivered,
                    empty,
                    passes,
                    cast(list[int], cvp) if isinstance(cvp, list) else None,
                )
                m["n_facts"] = len(facts)
                if uid == lead:
                    m.update(item_m)
                payload = judge_payload(chunk, facts, [claim_view(c) for c in stored]) if stored else None
                out.append(_Pending(uid, item, chunk, facts, stored, m, payload))
        return out

    def units(
        self, pack: Pack, item_outputs: Mapping[str, Any], calls: Sequence[Mapping[str, Any]]
    ) -> list[UnitResult]:
        xd.ensure_registered()
        pend = self._pending(pack, item_outputs, calls)
        reqs = [judge_request(p.unit_id, p.payload) for p in pend if p.payload is not None]
        canaries = [c for c in self.canaries if c.suite == SUITE]
        creqs = [judge_request(c.canary_id, c.payload, bypass_cache=True) for c in canaries]
        results: list[JudgeResult[ExtractJudgement]] = (
            self.judge.judge_many([*reqs, *creqs], ExtractJudgement) if reqs or creqs else []
        )
        by_unit = {r.item_id: r for r in results[: len(reqs)]}
        cres = results[len(reqs) :]
        warn_unjudged(SUITE, cres)
        self._info = JudgeInfo(
            judge_id=self.judge.judge_id,
            prompt_sha=rubric_sha(),
            identity_drift=tuple(self.judge.identity_drift),
            canary_results=tuple(
                canary_correct(c, r.verdict if r.ok else None)
                for c, r in zip(canaries, cres, strict=True)
                if not r.not_judged
            ),
            canary_unanswered=unanswered_by_kind(canaries, cres),
        )
        return [self._unit(p, by_unit.get(p.unit_id)) for p in pend]

    def _unit(self, p: _Pending, res: JudgeResult[ExtractJudgement] | None) -> UnitResult:
        m = dict(p.metrics)
        n_f, n_s = len(p.facts), len(p.stored)
        judge: dict[str, Any] | None = None
        verdict: ExtractJudgement | None = None
        if p.payload is not None:
            err = None
            if res is None or not res.ok or res.verdict is None:
                err = (res.error if res is not None else None) or "no judge answer"
            else:
                err = check_judgement(p.payload, res.verdict)
                verdict = res.verdict if err is None else None
            if verdict is None:
                m["judged"] = False
                return self._make(p, m, {"error": err, "judge_id": res.judge_id if res else None}, None)
            judge = {
                "judge_id": res.judge_id if res else None,
                "cached": bool(res and res.cached),
                "facts": {v.fact_id: {"verdict": v.verdict, "claim": v.claim} for v in verdict.facts},
                "claims": [
                    {
                        "claim_id": str(p.stored[c.claim].get("claim_id") or ""),
                        "label": c.label,
                        "reason": (c.reason or "other") if c.label == "P" else None,
                    }
                    for c in sorted(verdict.claims, key=lambda c: c.claim)
                ],
            }
        counts: dict[str, int] = dict.fromkeys(("matched", "partial", "missing"), 0)
        labels: dict[str, int] = dict.fromkeys(("S", "P", "U", "J"), 0)
        reasons: dict[str, int] = dict.fromkeys(P_REASONS, 0)
        rescued: dict[str, int] = dict.fromkeys(("S", "P", "U", "J"), 0)
        if verdict is not None:
            for v in verdict.facts:
                counts[v.verdict] += 1
            for c in verdict.claims:
                labels[c.label] += 1
                if judge_rescued(p.stored[c.claim]):
                    rescued[c.label] += 1
                if c.label == "P":
                    reasons[c.reason or "other"] += 1
        else:
            counts["missing"] = n_f  # nothing stored (or not delivered): every gold fact is missing
        m["judged"] = True
        m.update(counts)
        m.update({f"judge_{k}": v for k, v in labels.items()})
        m.update({f"P_{k}": v for k, v in reasons.items()})
        m.update({f"rescued_{k}": v for k, v in rescued.items()})
        m["rescued_bad"] = rescued["U"] + rescued["J"]
        r = (counts["matched"] + 0.5 * counts["partial"]) / n_f if n_f else None
        prec = (labels["S"] + 0.5 * labels["P"]) / n_s if n_s else None
        if r is not None:
            m["keyfact_recall"] = r
        if prec is not None:
            m["claim_precision"] = prec
        adj = (labels["S"] + 0.5 * labels["P"]) / (n_s + m["rescued_bad"]) if n_s else None
        g = 1.0 - JUDGE_RELIANCE_WEIGHT * (float(m.get("judged_n") or 0) / n_s if n_s else 0.0)
        if not m["delivered"]:
            s = 0.0
        elif n_f == 0:
            s = g * (1.0 if n_s == 0 else float(adj or 0.0))
        else:
            s = 0.0 if n_s == 0 else g * f1(float(r or 0.0), float(adj or 0.0))
        return self._make(p, m, judge, 100.0 * s)

    @staticmethod
    def _make(
        p: _Pending, m: dict[str, Any], judge: dict[str, Any] | None, score: float | None
    ) -> UnitResult:
        return UnitResult(
            unit_id=p.unit_id,
            item_id=p.item.item_id,
            language=p.item.language,
            topic=p.item.topic,
            family=None,
            metrics=m,
            judge=judge,
            score=score,
            cluster_id=p.item.item_id,
        )

    # ------------------------------------------------------------------ aggregate

    def aggregate(self, units: Sequence[UnitResult]) -> dict[str, dict[str, float | None]]:
        return {mid: aggregate_by_language(units, lambda u: u.language, fn) for mid, fn in AGGREGATES.items()}

    def judge_info(self) -> JudgeInfo:
        return self._info


# ---------------------------------------------------------------------------------------------- factory


class JudgeNotConfigured(LookupError):
    pass


def pack_canaries(pack: Pack) -> list[JudgeCanary]:
    """The pack's extract canaries, or (none shipped) the generated default set."""
    own = [c for c in pack.canaries if c.suite == SUITE]
    return own or make_canaries(pack.items)


def make_scorer(pack: Pack, judge: JudgeClient | None = None) -> ExtractScorer:
    """``kmeval.scoring.extract.make_scorer(pack)``: the API rescore hook. Without an explicit judge the
    client comes from :func:`judge_from_env`; an unconfigured judge raises the API's ``ScorerUnavailable``
    (answered 501), since every extract headline needs the judge."""
    if pack.manifest.suite != SUITE:
        raise ValueError(f"pack {pack.manifest.pack_id} is a {pack.manifest.suite} pack")
    j = judge if judge is not None else judge_from_env(scope=pack.manifest.pack_id)
    if j is None:
        msg = (
            "kmeval.scoring.extract.make_scorer: no judge configured "
            "(set KMEVAL_JUDGE_BASE_URL and KMEVAL_JUDGE_KEY_FILE / KMEVAL_JUDGE_API_KEY)"
        )
        try:
            from kmeval.api.deps import ScorerUnavailable
        except ImportError:  # pragma: no cover - the API is always importable in the kmeval tree
            raise JudgeNotConfigured(msg) from None
        raise ScorerUnavailable(msg)
    xd.ensure_registered()
    return ExtractScorer(judge=j, canaries=pack_canaries(pack))


__all__ = [
    "AGGREGATES",
    "CANARY_DEFECTS",
    "ClaimLabel",
    "ExtractJudgement",
    "ExtractScorer",
    "FactVerdict",
    "JudgeNotConfigured",
    "RUBRIC_PATH",
    "SCORER_VERSION",
    "canary_correct",
    "canonical_claims",
    "check_judgement",
    "claim_view",
    "has_negation_cue",
    "judge_from_env",
    "judge_payload",
    "judge_request",
    "make_canaries",
    "make_scorer",
    "pack_canaries",
    "polarity_double",
    "render_messages",
    "rubric_sha",
    "script_matches",
]
