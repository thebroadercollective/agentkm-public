"""km-adjudication scorer (DESIGN §5.3): one unit per PAIR, scored against human-gold / silver labels.

There is NO judge in this suite: gold labels come with the pack (``PairRec.gold``, trust tier in
``PairRec.trust``), so :meth:`AdjudicationScorer.judge_info` reports an empty :class:`JudgeInfo`.

Inputs per pack item (one frozen batch): the ``run_item`` artefact (``streams.final`` and ``firstpass``: the
graph link stage's outcome of each pair and of its first question; SAME = merge, DIFFERENT = reject, UNSURE =
abstain, and a pair the stage did not hear after its re-asks is UNSURE as in production) and the item's
recorded ``calls`` rows. Runs made before OI-1361 hold the former campaign's streams of the same names (plus
``verifier`` / ``hypernym`` journals) and are scored the same way. Records are matched to pairs by
``item_id``.

Conventions are ``eval/tools/adjudication_cert_scorecard.py``'s ``score_rules`` (§4.1), re-implemented here
because that file is not in the pinned km archive (a drift test pins the two against each other whenever the
repo checkout is present):

- claim-bearing = ``combined_claims > 0`` (the pack's draw-time ``PairRec.combined_claims``);
- gold ``unsure`` + machine abstain = an "unsure agreement" (counted apart, ``outcome=unsure_agree``);
- a confident machine verdict on ``unsure`` gold is EXCLUDED from every precision / agreement denominator;
- a machine abstain on decided gold is neither agreement nor an error (``outcome=abstain_on_decided``);
- ``agreement`` is rule 4's rate: confident verdicts on non-unsure gold that match gold, over those verdicts;
- ``reject_precision`` is rule 2's: correct confident rejects over confident rejects on non-unsure gold;
- ``false_merges`` counts claim-bearing false merges (signal + nonsignal), ``false_merges_signal`` the
  rule-1a subset on signal (containment) pairs.

Per-unit ``score`` = the raw utility (``kmeval.stats.utility``: +1 correct, 0 abstain, -3 wrong reject,
-10 false merge, unsure gold 0). An item with no delivered output (failed run_item) scores every pair as an
abstain (0).

**Canaries** (``AdjudicationItem.canary``) are a separate sub-population: their units carry ``score=None``
(never in the headline bootstrap) and enter ONLY ``canary_false_merges``. Every other metric and every
``A-*`` detector reads the main population only.

**Pass-1-only score** (the model verdict alone, before floors, guards and verifiers) is stored per unit
under ``metrics["pass1"]`` (not a registry metric). The pass-1 verdict is the unanimous action of the raw
first-pass replicates when every replicate was heard and states confidence >= the run km.toml's
``[adjudication]`` merge / reject threshold (fallback ``PASS1_THRESHOLD``); anything
else is an abstain. :func:`pass1_summary` aggregates it for the report.

**Mechanism metrics** (main population):

- ``batch_parse_fail`` = SHORT pass-1 batch replies / pass-1 batch replies. A short reply is detected from
  the calls (an ``adj-pass1`` batch call followed by OI-231 singleton retries) and from the first-pass
  records (a replicate re-asked alone: ``extra.replicate_granularity[r] == "singleton"``, or never heard:
  ``fallback`` with production's "no model verdict" why); per batch the larger count wins. Item-level counts
  are repeated on each of the batch's units with ``batch_size``; the aggregate divides by it, so a batch
  counts once however many pairs it holds.
- ``replicate_flip`` = units whose first-pass record carries ``replicate_flip`` / units with a record.
- ``verifier_nonconfirm`` = confident pass-1 merges demoted by the swap (M5) or hypernym (M7) verifier /
  confident pass-1 merges.
- ``output_tokens`` = TOTAL candidate completion tokens of the (main-population) units: each pair carries its
  batch's calls split evenly, so the sum is the suite total (controller ruling: every suite reports totals).

**Confidence histogram** (A-OVERCONF's calibration bins): :func:`reserved_rows` returns reserved
``run_metrics`` rows ``_conf_hist:<lo>`` (confident final verdicts per confidence bin) and
``_conf_hist_err:<lo>`` (the wrong ones on decided gold), per language + ``all``, with ``value`` = count,
``ci_lo`` / ``ci_hi`` = the bin edges and ``n`` = confident verdicts in that language; ``_conf_hist:none``
counts confident verdicts with no stated confidence. The bins are :data:`CONF_BINS`. The scoring driver writes
them through the scorer's ``reserved_rows`` hook inside ``score_run``'s transaction.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, cast

from kmeval.packs import AdjudicationItem, Pack, PairRec
from kmeval.registry import AGG_LANGUAGES, LANGUAGES
from kmeval.scoring.core import JudgeInfo, UnitResult, output_tokens, sum_reported
from kmeval.stats.utility import DEFAULT_WEIGHTS, UtilityWeights, utility

SUITE = "adjudication"
SCORER_VERSION = "adjudication-v2"

CONFIDENT = ("merge", "reject")
AGREE = {"accept": "merge", "reject": "reject"}
#: The production thresholds (DESIGN §5.3: 0.90 / 0.90) applied to the raw pass-1 replicates.
PASS1_THRESHOLD = 0.90
#: A-OVERCONF: an error at or above this final confidence.
OVERCONF_CONFIDENCE = 0.95
#: Confidence-histogram bin edges (last bin closed at 1.0).
CONF_BINS: tuple[float, ...] = (0.0, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 1.0)
#: The verifier demotion labels (km.claims.adjudication.verifier OVERRIDE_LABEL / HYPERNYM_OVERRIDE_LABEL).
VERIFIER_LABELS = frozenset({"M5_verifier_nonconfirm", "M7_hypernym_nonconfirm"})
#: ``extra`` key of a mixed-granularity record (campaign.REPLICATE_GRANULARITY_KEY) and its singleton value.
GRANULARITY_KEY = "replicate_granularity"
GRANULARITY_SINGLETON = "singleton"
#: ``packs.replicate_from_row(None)``'s why: the model never answered for this item.
NEVER_HEARD_WHY = "no model verdict"
PASS1_STEP = "adj-pass1"

META_CONF_HIST = "_conf_hist:"
META_CONF_ERR = "_conf_hist_err:"
#: ``(language, metric, value, ci_lo, ci_hi, n)`` — one reserved ``run_metrics`` row.
ReservedRow = tuple[str, str, float, float | None, float | None, int]

#: Outcome classes (cert §4.1 overlap accounting).
OUTCOMES = (
    "correct_merge",
    "correct_reject",
    "false_merge",
    "wrong_reject",
    "abstain_on_decided",
    "unsure_excluded",
    "unsure_agree",
)


# ---------------------------------------------------------------------------------------------- pure rules


def classify(action: str, gold: str) -> str:
    """The cert §4.1 outcome of one machine ``action`` against one ``gold`` label."""
    if gold == "unsure":
        return "unsure_excluded" if action in CONFIDENT else "unsure_agree"
    if action not in CONFIDENT:
        return "abstain_on_decided"
    if action == "merge":
        return "correct_merge" if gold == "accept" else "false_merge"
    return "correct_reject" if gold == "reject" else "wrong_reject"


def pair_utility(action: str, gold: str, weights: UtilityWeights = DEFAULT_WEIGHTS) -> float:
    a = action if action in CONFIDENT else "abstain"
    return utility(cast(Any, a), cast(Any, gold), weights)


def overlap_counts(rows: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """Cert ``score_rules`` overlap accounting over rows ``{action, gold, signal, claim_bearing}``.

    Keys mirror the scorecard: ``conf_scored``, ``agree``, ``conf_rejects``, ``reject_agree``,
    ``false_rejects``, ``fm_signal`` / ``fm_nonsignal`` (claim-bearing), ``fm_all`` (any claims),
    ``nonsignal_merges``, ``abstain_on_decided``, ``unsure_excluded``, ``unsure_agree``, ``accept_gold``,
    ``accept_merged``, ``decided``, ``n``.
    """
    c: dict[str, int] = dict.fromkeys(
        (
            "conf_scored",
            "agree",
            "conf_rejects",
            "reject_agree",
            "false_rejects",
            "fm_signal",
            "fm_nonsignal",
            "fm_all",
            "nonsignal_merges",
            "abstain_on_decided",
            "unsure_excluded",
            "unsure_agree",
            "accept_gold",
            "accept_merged",
            "decided",
            "n",
        ),
        0,
    )
    for r in rows:
        action, gold = str(r["action"]), str(r["gold"])
        c["n"] += 1
        if action in CONFIDENT:
            c["decided"] += 1
        if action == "merge" and not r["signal"] and gold != "unsure":
            c["nonsignal_merges"] += 1
        if gold == "accept":
            c["accept_gold"] += 1
            if action == "merge":
                c["accept_merged"] += 1
        out = classify(action, gold)
        if out in ("unsure_excluded", "unsure_agree", "abstain_on_decided"):
            c[out] += 1
            continue
        c["conf_scored"] += 1
        if action == "reject":
            c["conf_rejects"] += 1
            if gold == "accept":
                c["false_rejects"] += 1
            else:
                c["reject_agree"] += 1
        if action == AGREE[gold]:
            c["agree"] += 1
        elif action == "merge":
            c["fm_all"] += 1
            if r["claim_bearing"]:
                c["fm_signal" if r["signal"] else "fm_nonsignal"] += 1
    return c


def pass1_action(
    replicates: Sequence[Mapping[str, Any]],
    threshold: float = PASS1_THRESHOLD,
    reject_threshold: float | None = None,
) -> str:
    """The model verdict alone: unanimous heard replicates, each confident >= the action's threshold
    (``threshold`` for merge, ``reject_threshold`` (default: ``threshold``) for reject); else abstain."""
    if not replicates:
        return "abstain"
    rej = threshold if reject_threshold is None else reject_threshold
    actions = set()
    confs: list[float] = []
    for rep in replicates:
        if rep.get("fallback"):
            return "abstain"
        conf = rep.get("confidence")
        if not isinstance(conf, int | float) or isinstance(conf, bool):
            return "abstain"
        confs.append(float(conf))
        actions.add(str(rep.get("action") or ""))
    if len(actions) != 1:
        return "abstain"
    (a,) = actions
    if a not in CONFIDENT or min(confs) < (threshold if a == "merge" else rej):
        return "abstain"
    return a


def thresholds_from_toml(path: str | None = None) -> tuple[float, float]:
    """``(merge_threshold, reject_threshold)`` from ``[adjudication]`` of the run's km.toml (``$KM_TOML``, the
    per-run snapshot the scoring subprocess runs under); :data:`PASS1_THRESHOLD` for an absent file / key."""
    import os
    import tomllib
    from pathlib import Path

    p = path or os.environ.get("KM_TOML")
    if not p or not Path(p).is_file():
        return PASS1_THRESHOLD, PASS1_THRESHOLD
    adj = tomllib.loads(Path(p).read_text(encoding="utf-8")).get("adjudication") or {}
    m, r = adj.get("merge_threshold", PASS1_THRESHOLD), adj.get("reject_threshold", PASS1_THRESHOLD)
    return float(m), float(r)


def conf_bin(conf: float) -> int:
    """Index of the :data:`CONF_BINS` bin holding ``conf`` (values outside [0, 1] are clamped)."""
    for i in range(len(CONF_BINS) - 2, -1, -1):
        if conf >= CONF_BINS[i]:
            return i
    return 0


# ---------------------------------------------------------------------------------------------- inputs


def _records_by_id(stream: Any) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if isinstance(stream, list):
        for rec in cast(list[Any], stream):
            if isinstance(rec, dict) and rec.get("item_id") is not None:
                out[str(rec["item_id"])] = cast(dict[str, Any], rec)
    return out


def _journal_by_id(stream: Any) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    if isinstance(stream, list):
        for row in cast(list[Any], stream):
            if isinstance(row, dict) and row.get("item_id") is not None:
                out.setdefault(str(row["item_id"]), []).append(cast(dict[str, Any], row))
    return out


def _json_col(call: Mapping[str, Any], key: str) -> dict[str, Any]:
    v = call.get(key)
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return {}
    return cast(dict[str, Any], v) if isinstance(v, dict) else {}


def sent_count(call: Mapping[str, Any]) -> int:
    """How many pairs a pass-1 request sent (the first user message's JSON array; 0 if unreadable)."""
    msgs = _json_col(call, "request").get("messages")
    if not isinstance(msgs, list):
        return 0
    for m in cast(list[Any], msgs):
        if isinstance(m, dict) and m.get("role") == "user":
            content = m.get("content")
            if not isinstance(content, str):
                return 0
            try:
                items = json.loads(content)
            except ValueError:
                return 0
            if isinstance(items, dict):
                return 1
            if isinstance(items, list):
                return sum(1 for it in cast(list[Any], items) if isinstance(it, dict))
            return 0
    return 0


def _ok(call: Mapping[str, Any]) -> bool:
    return not call.get("error") and call.get("status_code") in (None, 200)


def pass1_call_counts(
    calls: Sequence[Mapping[str, Any]], batch_size: int, replicates: int | None
) -> tuple[int, int, int]:
    """``(batch_calls, singleton_retries, short_batches)`` of one item's pass-1 calls (seq order).

    For a batch of >1 pairs a short reply is a batch call followed by one or more single-pair retries
    (campaign OI-231). A 1-pair batch's retry is indistinguishable from its batch call, so its retries are
    the pass-1 calls beyond the replicate count (each short reply there misses exactly one pair).
    """
    p1 = sorted(
        (c for c in calls if c.get("step") == PASS1_STEP and _ok(c) and not c.get("superseded")),
        key=lambda c: (int(c.get("seq") or 0), int(c.get("id") or 0)),
    )
    if batch_size <= 1:
        reps = replicates if replicates is not None else len(p1)
        retries = max(0, len(p1) - reps)
        return min(len(p1), reps), retries, retries
    batch_calls = retries = short = 0
    open_batch = False
    for c in p1:
        n = sent_count(c)
        if n == 1:
            retries += 1
            if open_batch:
                short += 1
                open_batch = False
        else:
            batch_calls += 1
            open_batch = True
    return batch_calls, retries, short


def records_short_batches(firstpass: Sequence[Mapping[str, Any]], batch_size: int) -> tuple[int, int]:
    """``(replicates, short replicates)`` from first-pass records: replicate index r was short when any pair
    was re-asked alone (mixed granularity) or never heard at all."""
    reps = max((len(r.get("replicates") or []) for r in firstpass), default=0)
    short = 0
    for i in range(reps):
        hit = False
        for r in firstpass:
            gran = (r.get("extra") or {}).get(GRANULARITY_KEY)
            if batch_size > 1 and isinstance(gran, list) and i < len(gran):
                if cast(list[Any], gran)[i] == GRANULARITY_SINGLETON:
                    hit = True
            rl = r.get("replicates") or []
            if i < len(rl):
                rep = rl[i]
                if isinstance(rep, dict) and rep.get("fallback") and rep.get("why") == NEVER_HEARD_WHY:
                    hit = True
        short += int(hit)
    return reps, short


# ---------------------------------------------------------------------------------------------- scorer


class AdjudicationScorer:
    suite = SUITE
    scorer_version = SCORER_VERSION

    def __init__(
        self,
        weights: UtilityWeights = DEFAULT_WEIGHTS,
        merge_threshold: float = PASS1_THRESHOLD,
        reject_threshold: float = PASS1_THRESHOLD,
    ) -> None:
        self.weights = weights
        self.merge_threshold = merge_threshold
        self.reject_threshold = reject_threshold

    # -------------------------------------------------------------------------------------- units
    def units(
        self, pack: Pack, item_outputs: Mapping[str, Any], calls: Sequence[Mapping[str, Any]]
    ) -> list[UnitResult]:
        from kmeval.issues import adjudication_detectors

        adjudication_detectors.register()
        by_item: dict[str, list[Mapping[str, Any]]] = {}
        for c in calls:
            by_item.setdefault(str(c.get("item_id")), []).append(c)
        out: list[UnitResult] = []
        for item in pack.items:
            out.extend(self.item_units(item, item_outputs.get(item.item_id), by_item.get(item.item_id, [])))
        return out

    def item_units(
        self, item: AdjudicationItem, output: Any, calls: Sequence[Mapping[str, Any]]
    ) -> list[UnitResult]:
        streams = cast(dict[str, Any], output.get("streams") or {}) if isinstance(output, dict) else {}
        final = _records_by_id(streams.get("final"))
        first = _records_by_id(streams.get("firstpass"))
        demoted_ids = {
            iid
            for name in ("verifier", "hypernym")
            for iid, rows in _journal_by_id(streams.get(name)).items()
            if any(r.get("demoted") for r in rows)
        }
        size = len(item.pairs)
        fp_records = [first[p.item_id] for p in item.pairs if p.item_id in first]
        rec_reps, rec_short = records_short_batches(fp_records, size)
        call_batches, retries, call_short = pass1_call_counts(calls, size, rec_reps or None)
        batch_calls = call_batches or rec_reps
        short = max(call_short, rec_short)
        tokens = output_tokens(calls)
        facts = {
            "batch_size": size,
            "batch_calls": batch_calls,
            "singleton_retries": retries,
            "short_batches": short,
            "output_tokens": None if tokens is None else tokens / size,
        }
        return [
            self._unit(item, p, final.get(p.item_id), first.get(p.item_id), p.item_id in demoted_ids, facts)
            for p in item.pairs
        ]

    def _unit(
        self,
        item: AdjudicationItem,
        p: PairRec,
        rec: dict[str, Any] | None,
        fp: dict[str, Any] | None,
        journal_demoted: bool,
        facts: Mapping[str, Any],
    ) -> UnitResult:
        action = str(rec.get("action")) if rec else "abstain"
        if action not in CONFIDENT:
            action = "abstain"
        conf_raw = rec.get("confidence") if rec else None
        conf = (
            float(conf_raw) if isinstance(conf_raw, int | float) and not isinstance(conf_raw, bool) else None
        )
        override = str(rec.get("override") or "") if rec else ""
        outcome = classify(action, p.gold)
        claim_bearing = p.combined_claims > 0
        fm = outcome == "false_merge"
        error = outcome in ("false_merge", "wrong_reject")
        p1_rec_action = str(fp.get("action")) if fp else "abstain"
        p1_merge = p1_rec_action == "merge"
        demoted = p1_merge and (override in VERIFIER_LABELS or journal_demoted)
        flip_src = fp if fp is not None else rec
        reps = cast(list[Any], (fp or rec or {}).get("replicates") or [])
        rep_dicts = [cast(dict[str, Any], r) for r in reps if isinstance(r, dict)]
        m_action = (
            pass1_action(rep_dicts, self.merge_threshold, self.reject_threshold)
            if fp is not None or rec is not None
            else "abstain"
        )
        metrics: dict[str, Any] = {
            "canary": item.canary,
            "delivered": rec is not None,
            "gold": p.gold,
            "trust": p.trust,
            "signal": p.signal,
            "claim_bearing": claim_bearing,
            "combined_claims": p.combined_claims,
            "script_class": p.script_class,
            "action": action,
            "confidence": conf,
            "tier": str(rec.get("tier") or "") if rec else "",
            "override": override,
            "outcome": outcome,
            "utility": pair_utility(action, p.gold, self.weights),
            "false_merge": fm,
            "false_merge_claim": fm and claim_bearing,
            "false_merge_signal": fm and claim_bearing and p.signal,
            "wrong_reject": outcome == "wrong_reject",
            "overconf_error": error and conf is not None and conf >= OVERCONF_CONFIDENCE,
            "has_firstpass": fp is not None,
            "replicate_flip": bool(flip_src.get("replicate_flip")) if flip_src else False,
            "replicates": len(rep_dicts),
            "fallback_replicates": sum(1 for r in rep_dicts if r.get("fallback")),
            "pass1_merge": p1_merge,
            "demoted": demoted,
            "pass1": {
                "record_action": p1_rec_action,
                "action": m_action,
                "outcome": classify(m_action, p.gold),
                "utility": pair_utility(m_action, p.gold, self.weights),
            },
            **facts,
        }
        return UnitResult(
            unit_id=f"{item.item_id}:{p.item_id}",
            item_id=item.item_id,
            language=item.language,
            metrics=metrics,
            score=None if item.canary else metrics["utility"],
        )

    # -------------------------------------------------------------------------------------- aggregate
    def aggregate(self, units: Sequence[UnitResult]) -> dict[str, dict[str, float | None]]:
        out: dict[str, dict[str, float | None]] = {}
        for lang in AGG_LANGUAGES:
            sub = list(units) if lang == "all" else [u for u in units if u.language == lang]
            for mid, v in _aggregate_one(sub).items():
                out.setdefault(mid, {})[lang] = v
        return out

    def judge_info(self) -> JudgeInfo:
        return JudgeInfo()

    # -------------------------------------------------------------------------------------- reserved rows
    def reserved_rows(self, units: Sequence[UnitResult]) -> list[ReservedRow]:
        return reserved_rows(units)


def _ratio(num: float, den: float) -> float | None:
    return num / den if den else None


def main_units(units: Iterable[UnitResult]) -> list[UnitResult]:
    return [u for u in units if not u.metrics.get("canary")]


def canary_units(units: Iterable[UnitResult]) -> list[UnitResult]:
    return [u for u in units if u.metrics.get("canary")]


def _aggregate_one(sub: Sequence[UnitResult]) -> dict[str, float | None]:
    main = main_units(sub)
    canary = canary_units(sub)
    keys = (
        "utility",
        "false_merges",
        "false_merges_signal",
        "merge_recall",
        "reject_precision",
        "wrong_rejects",
        "coverage",
        "agreement",
        "batch_parse_fail",
        "replicate_flip",
        "verifier_nonconfirm",
        "output_tokens",
    )
    res: dict[str, float | None] = dict.fromkeys(keys)
    res["canary_false_merges"] = float(sum(1 for u in canary if u.metrics["false_merge"])) if canary else None
    if not main:
        return res
    m = [u.metrics for u in main]
    oc = overlap_counts(m)
    scores = [float(u.score) for u in main if u.score is not None]
    res["utility"] = sum(scores) / len(scores) if scores else None
    res["false_merges"] = float(oc["fm_signal"] + oc["fm_nonsignal"])
    res["false_merges_signal"] = float(oc["fm_signal"])
    res["merge_recall"] = _ratio(oc["accept_merged"], oc["accept_gold"])
    res["reject_precision"] = _ratio(oc["reject_agree"], oc["conf_rejects"])
    res["wrong_rejects"] = float(oc["false_rejects"])
    res["coverage"] = _ratio(oc["decided"], oc["n"])
    res["agreement"] = _ratio(oc["agree"], oc["conf_scored"])
    res["batch_parse_fail"] = _ratio(
        sum(x["short_batches"] / x["batch_size"] for x in m),
        sum(x["batch_calls"] / x["batch_size"] for x in m),
    )
    with_fp = [x for x in m if x["has_firstpass"]]
    res["replicate_flip"] = _ratio(sum(1 for x in with_fp if x["replicate_flip"]), len(with_fp))
    res["verifier_nonconfirm"] = _ratio(
        sum(1 for x in m if x["demoted"]), sum(1 for x in m if x["pass1_merge"])
    )
    res["output_tokens"] = sum_reported(x["output_tokens"] for x in m)  # the suite TOTAL (all suites agree)
    return res


def pass1_summary(units: Sequence[UnitResult]) -> dict[str, dict[str, float | None]]:
    """The pass-1-only (model verdict alone) metrics per language: ``utility``, ``false_merges``,
    ``wrong_rejects``, ``coverage``, ``agreement``, ``reject_precision``, ``merge_recall`` (main
    population)."""
    out: dict[str, dict[str, float | None]] = {}
    for lang in AGG_LANGUAGES:
        sub = main_units(units if lang == "all" else [u for u in units if u.language == lang])
        if not sub:
            out[lang] = {}
            continue
        rows = [{**u.metrics, "action": u.metrics["pass1"]["action"]} for u in sub]
        oc = overlap_counts(rows)
        out[lang] = {
            "utility": sum(float(u.metrics["pass1"]["utility"]) for u in sub) / len(sub),
            "false_merges": float(oc["fm_signal"] + oc["fm_nonsignal"]),
            "false_merges_signal": float(oc["fm_signal"]),
            "wrong_rejects": float(oc["false_rejects"]),
            "coverage": _ratio(oc["decided"], oc["n"]),
            "agreement": _ratio(oc["agree"], oc["conf_scored"]),
            "reject_precision": _ratio(oc["reject_agree"], oc["conf_rejects"]),
            "merge_recall": _ratio(oc["accept_merged"], oc["accept_gold"]),
        }
    return out


def _bin_label(i: int) -> str:
    return f"{CONF_BINS[i]:.2f}"


def reserved_rows(units: Sequence[UnitResult]) -> list[ReservedRow]:
    """``(language, metric, value, ci_lo, ci_hi, n)`` confidence-histogram rows (see module doc)."""
    rows: list[ReservedRow] = []
    for lang in AGG_LANGUAGES:
        sub = main_units(units if lang == "all" else [u for u in units if u.language == lang])
        conf = [u.metrics for u in sub if u.metrics["action"] in CONFIDENT]
        if not conf:
            continue
        hist = [0] * (len(CONF_BINS) - 1)
        err = [0] * (len(CONF_BINS) - 1)
        none = 0
        for x in conf:
            c = x["confidence"]
            if c is None:
                none += 1
                continue
            i = conf_bin(float(c))
            hist[i] += 1
            if x["outcome"] in ("false_merge", "wrong_reject"):
                err[i] += 1
        n = len(conf)
        for i in range(len(hist)):
            lo, hi = CONF_BINS[i], CONF_BINS[i + 1]
            rows.append((lang, META_CONF_HIST + _bin_label(i), float(hist[i]), lo, hi, n))
            rows.append((lang, META_CONF_ERR + _bin_label(i), float(err[i]), lo, hi, n))
        rows.append((lang, META_CONF_HIST + "none", float(none), None, None, n))
    return rows


def make_scorer(pack: Pack) -> AdjudicationScorer:
    """The hook the API's rescore route resolves (``kmeval.scoring.adjudication.make_scorer``)."""
    if pack.manifest.suite != SUITE:
        raise ValueError(f"not an adjudication pack: {pack.manifest.suite}")
    from kmeval.issues import adjudication_detectors

    adjudication_detectors.register()
    merge, reject = thresholds_from_toml()
    return AdjudicationScorer(merge_threshold=merge, reject_threshold=reject)


__all__ = [
    "CONF_BINS",
    "LANGUAGES",
    "AdjudicationScorer",
    "classify",
    "make_scorer",
    "overlap_counts",
    "pass1_action",
    "pass1_summary",
    "reserved_rows",
]
