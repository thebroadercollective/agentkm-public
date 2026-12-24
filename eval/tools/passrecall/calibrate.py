"""The zero-cost calibration: the bar and the card's evidence lines, from STORED real outputs. No model call.

Inputs are text-free captures of extractions that already exist (``capture.capture_from_output`` over stored prepare
outputs of the same pack), by label:

* ``run_a``   a stored run of the incumbent extractor at a pass cap of three or more (required);
* ``run_b``   an INDEPENDENT second stored run of the same kind (optional, strongly wanted: without it the known-bad
              is the run the bar was frozen on, and there is no rerun);
* ``twopass…`` a stored run of the incumbent at the TWO-pass cap (optional, report-only): its level at its own stop is
              printed beside ``run_a``'s level after round two (review r1, finding m4);
* any other   reported, not used.

**What the runs are is checked, not taken on the label's word** (review r1, finding M2). The calibration records each
label's scoring id and run id, the sha256 of its input files and the stored runs' model and code identity, and it
prints CALIBRATION FAIL when ``run_a`` or ``run_b`` carries no identity, holds no unit with more than
:data:`~passrecall.verdict.BASE_PASS` valid passes or no claim first sighted after that pass, does not cover every item
of the pack, or when the two labels are one stored run (the same run id, the same scoring id, or byte-identical
captures).

What it freezes, for EACH leg of the rule (one assertion per fact with wide spans by island since card r3; one span island per fact — ``match``): the
reference level ``r_bad`` (``run_a``'s pooled recall after pass :data:`~passrecall.verdict.BASE_PASS`), the leg's
ceiling on this pack (every gold fact quoted by its own claim, ``arms.every_fact``) and its bar
(``verdict.bar_value``), over the DECISION SET (the scored, fact-bearing chunks of the items ``run_a`` covers).

What it shows, on real data, with the WHOLE verdict rule (both legs) — and each line can come out the wrong way:

* **C3 known-bad (real).** The other stored run at its own stop. The lead says a third pass recovers about a fifth of
  the misses, so the rule should FAIL it. If it does not, the stored extraction itself already recovers the registered
  share: the card's known-bad does not exist, the calibration says CALIBRATION FAIL, and the question may be
  answerable from stored data alone.
* **C3 known-good (synthesized, owner ruling R-139-13).** That same run's two-pass state with
  :data:`GOOD_SHARE` of its missed facts recovered at the next pass (``arms.recover_missed``) must PASS. Its
  planted claims quote the gold anchors exactly — the scorer's best case — so this line shows the rule and the
  band, not that a real better extraction is credited.
* **C3 known-worse, re-carved (synthesized, R-139-13; review r1, finding M1).** The known-bad run with every claim
  whose span covers two or more anchors duplicated under a new key in each later pass (``arms.recarve_wide``): no
  new text is claimed, so the rule must not read it better than its source, and the island leg must not move.
  Beside it, per stored run: how many credited facts rest on such a wide span.
* **C4.** P(same verdict) of both cases under a cluster bootstrap over items, and the DETECTION BAND: the same
  bootstrap at graded recovered shares (:data:`BAND_SHARES`), which says how far from the registered fraction a true
  recovery must be for the verdict to be repeatable.
* **C4 rerun.** The two stored runs, each to its own verdict.
* **C1.** Pairs that differ only in irrelevant ways (claim order, a two-character edge jitter) score equal; and this
  scorer's counts against an independent judge's stored labels, chunk by chunk, under a REGISTERED criterion (review
  r1, finding m2) the calibration fails on: the scorer may read above the judge's matched + partial on at most
  :data:`ATTR_MAX_SHARE_ABOVE_JUDGE` of a run's judged chunks, and its own recovery from the base pass to the stored
  runs' stop may sit at most :data:`ATTR_RECOVERY_TOLERANCE` from the judge's on record
  (:data:`JUDGE_RECOVERY_ON_RECORD`). Missing judge labels fail it too.

No reference here was produced by changing the model's input.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

from passrecall import arms, match, score, verdict
from passrecall.pack import Pack, facts_by_chunk

__all__ = [
    "ATTR_MAX_SHARE_ABOVE_JUDGE",
    "ATTR_RECOVERY_TOLERANCE",
    "BAND_SHARES",
    "GOOD_SHARE",
    "JUDGE_RECOVERY_ON_RECORD",
    "P_SAME_FLOOR",
    "SCHEMA",
    "calibrate",
    "determinism_line",
    "render",
]

#: v4 = card revision r3: the assertion leg credits wide spans by span island (``match.ASSERTION_LEG_RULE``); v5 = r3b:
#: the count without wide spans is frozen too, with its branch. A reading refuses bars frozen under another schema
#: (``verdict.Bars.from_calibration``).
SCHEMA = verdict.CALIBRATION_SCHEMA
#: The share of missed facts recovered in the synthesized known-good.
GOOD_SHARE = 0.75
#: The graded recovered shares of the detection band.
BAND_SHARES: tuple[float, ...] = (0.0, 0.25, 0.4, 0.6, 0.75, 0.9)
#: The floor P(same verdict) must reach for both card cases (owner ruling R-129-13).
P_SAME_FLOOR = 0.95
#: The edge jitter of the C1 irrelevance check, in characters on each side of a claim span.
JITTER_CHARS = 2
#: The production pass ceiling the per-pass curve is computed to (longer runs extend it in the reading).
DEFAULT_MAX_PASS = 6
REQUIRED_LABEL = "run_a"
REPLICATE_LABEL = "run_b"
#: Labels that start with this are stored TWO-pass runs: reported beside run_a's level after the base pass.
TWO_ROUND_PREFIX = "twopass"
_RANK = {"NO READING": -1, "FAIL": 0, "PASS": 1}

# ---- the registered C1 attribution criterion (card, field C1 and section 3; set BEFORE any stored output was read)
#: The largest share of a run's judged chunks on which the scorer's covered count may exceed the judge's
#: matched + partial. Upward departures are the PASS direction; beyond one chunk in ten they are no longer isolated.
ATTR_MAX_SHARE_ABOVE_JUDGE = 0.10
#: The other instrument's judged key-fact recall of the incumbent after two passes and with a third
#: (eval/reports/session-139/model-eval/calibration/FINDINGS-P6.txt, F14: 0.505 -> 0.608).
JUDGE_RECALL_BASE_ON_RECORD = 0.505
JUDGE_RECALL_STOP_ON_RECORD = 0.608
#: … which is this share of the facts missed after two passes (0.208).
JUDGE_RECOVERY_ON_RECORD = (JUDGE_RECALL_STOP_ON_RECORD - JUDGE_RECALL_BASE_ON_RECORD) / (
    1.0 - JUDGE_RECALL_BASE_ON_RECORD
)
#: How far the scorer's own recovery (base pass to the stored runs' stop, assertion leg, mean of the reference runs)
#: may sit from the judge's: half the distance from the judge's 0.21 to the registered fraction 0.5, rounded. A
#: scorer further off than that could by itself carry a run the judge reads at 0.21 more than half way to the bar.
ATTR_RECOVERY_TOLERANCE = 0.15


def _rows(
    pack: Pack, units: Sequence[Mapping[str, Any]], max_pass: int, theta: float
) -> list[score.ChunkRow]:
    out: list[score.ChunkRow] = []
    for u in units:
        if u.get("error_class"):
            continue
        out.extend(
            score.score_unit(pack.item(str(u["item_id"])), u, max_pass=max_pass, theta=theta)
        )
    return out


def _jitter(unit: Mapping[str, Any], *, reverse: bool, widen: int) -> dict[str, Any]:
    out = copy.deepcopy(dict(unit))
    for chunk in out.get("chunks", {}).values():
        claims = [
            dict(c, s=max(0, int(c["s"]) - widen), e=int(c["e"]) + widen)
            for c in (chunk.get("claims") or [])
        ]
        chunk["claims"] = list(reversed(claims)) if reverse else claims
    return out


def _irrelevant_pairs(
    pack: Pack, refs: Mapping[str, Sequence[Mapping[str, Any]]], max_pass: int, theta: float
) -> dict[str, Any]:
    chunks = same_order = same_jitter = same_jitter_isl = 0
    delta_facts = delta_facts_isl = 0
    for label in sorted(refs):
        for u in refs[label]:
            if u.get("error_class"):
                continue
            base = _rows(pack, [u], max_pass, theta)
            rev = _rows(pack, [_jitter(u, reverse=True, widen=0)], max_pass, theta)
            jit = _rows(pack, [_jitter(u, reverse=False, widen=JITTER_CHARS)], max_pass, theta)
            for b, r, j in zip(base, rev, jit, strict=True):
                chunks += 1
                same_order += int(b.matched == r.matched and b.matched_islands == r.matched_islands)
                same_jitter += int(b.matched == j.matched)
                same_jitter_isl += int(b.matched_islands == j.matched_islands)
                delta_facts += abs(b.matched[-1] - j.matched[-1])
                delta_facts_isl += abs(b.matched_islands[-1] - j.matched_islands[-1])
    return {
        "chunks": chunks,
        "order_reversed_identical": same_order,  # both legs
        "jitter_chars": JITTER_CHARS,
        "jitter_identical": same_jitter,  # the assertion leg
        "jitter_facts_moved_at_stop": delta_facts,
        "jitter_identical_islands": same_jitter_isl,  # the island leg
        "jitter_facts_moved_at_stop_islands": delta_facts_isl,
    }


def _attribution(
    pack: Pack,
    refs: Mapping[str, Sequence[Mapping[str, Any]]],
    judge_rows: Sequence[Mapping[str, Any]],
    max_pass: int,
    theta: float,
    dset: set[str],
) -> dict[str, Any]:
    """Per label: this scorer's covered count at the stop (assertion leg) against an independent judge's labels,
    chunk by chunk, over the judged chunks of the decision set."""
    by_label: dict[str, dict[str, Mapping[str, Any]]] = {}
    for row in judge_rows:
        facts = ((row.get("judge") or {}).get("facts")) or {}
        by_label.setdefault(str(row["label"]), {})[str(row["unit_id"])] = facts
    out: dict[str, Any] = {}
    for label in sorted(by_label):
        if label not in refs:
            continue
        rows = {f"{r.item_id}:{r.chunk_id}": r for r in _rows(pack, refs[label], max_pass, theta)}
        n = facts_n = mine = j_matched = j_partial = higher = lower = 0
        for unit_id, facts in sorted(by_label[label].items()):
            r = rows.get(unit_id)
            if r is None or r.n_facts == 0 or r.chunk_id not in dset:
                continue
            verdicts = [str((v or {}).get("verdict")) for v in facts.values()]
            m, p = verdicts.count("matched"), verdicts.count("partial")
            n += 1
            facts_n += r.n_facts
            mine += r.matched[-1]
            j_matched += m
            j_partial += p
            higher += int(r.matched[-1] > m + p)
            lower += int(r.matched[-1] < m)
        out[label] = {
            "chunks": n,
            "facts": facts_n,
            "scorer_covered": mine,
            "judge_matched": j_matched,
            "judge_partial": j_partial,
            "chunks_scorer_higher": higher,  # more than the judge's matched + partial
            "chunks_scorer_lower": lower,  # fewer than the judge's matched
            "chunks_within_judge_band": n - higher - lower,
            "share_scorer_higher": (higher / n) if n else None,
        }
    return out


def _first_pass(claim: Mapping[str, Any]) -> int:
    return min((int(p) for p in (claim.get("passes") or [1])), default=1)


def _run_facts(units: Sequence[Mapping[str, Any]], base_pass: int) -> dict[str, Any]:
    """What a set of stored captures IS, read off the captures themselves (text-free)."""
    good = [u for u in units if not u.get("error_class")]
    by_passes: dict[str, int] = {}
    for u in good:
        key = str(u.get("n_passes")) if isinstance(u.get("n_passes"), int) else "unrecorded"
        by_passes[key] = by_passes.get(key, 0) + 1
    execs = invalid = truncated = 0
    for u in good:
        for rec in u.get("pass_records") or []:
            execs += 1
            invalid += int(bool(rec.get("invalid_pass")))
            truncated += int(rec.get("truncation_failures") or 0)
    return {
        "units_by_passes": dict(sorted(by_passes.items())),
        "max_passes": max(
            (int(u["n_passes"]) for u in good if isinstance(u.get("n_passes"), int)), default=0
        ),
        "claims_first_sighted_after_base": sum(
            1
            for u in good
            for chunk in (u.get("chunks") or {}).values()
            for claim in chunk.get("claims") or []
            if _first_pass(claim) > base_pass
        ),
        "serve": {
            "pass_executions": execs,
            "invalid_pass_executions": invalid,
            "truncation_failures": truncated,
        },
    }


def _capture_blob(units: Sequence[Mapping[str, Any]]) -> str:
    """The captures of one label as canonical JSON, without the label: equal blobs are one stored run."""
    return json.dumps(
        sorted(
            (
                {k: v for k, v in u.items() if k not in ("label", "replicate")}
                for u in units
                if not u.get("error_class")
            ),
            key=lambda u: str(u["item_id"]),
        ),
        sort_keys=True,
        ensure_ascii=False,
    )


def _identity_problems(
    pack: Pack,
    refs: Mapping[str, Sequence[Mapping[str, Any]]],
    facts: Mapping[str, Mapping[str, Any]],
    ref_meta: Mapping[str, Mapping[str, Any]],
    base_pass: int,
) -> list[str]:
    """Why the reference runs are NOT what the card's lines call them (empty when they are)."""
    out: list[str] = []
    labels = [lab for lab in (REQUIRED_LABEL, REPLICATE_LABEL) if refs.get(lab)]
    pack_items = {it.item_id for it in pack.items}
    for lab in labels:
        ident = ref_meta.get(lab) or {}
        if not ident.get("scoring_id") or not ident.get("run_id"):
            out.append(
                f"{lab} carries no scoring id and run id: the calibration cannot say which stored run it read"
            )
        if facts[lab]["max_passes"] <= base_pass:
            out.append(
                f"{lab} has no unit with more than {base_pass} valid passes "
                f"(units by valid passes: {json.dumps(facts[lab]['units_by_passes'])}): it is not a run at a "
                "higher pass cap"
            )
        if facts[lab]["claims_first_sighted_after_base"] == 0:
            out.append(
                f"{lab} has no claim first sighted after pass {base_pass}: its per-claim sighting passes are "
                "missing, or it adds nothing after the base pass"
            )
        have = {str(u["item_id"]) for u in refs[lab] if not u.get("error_class")}
        if have != pack_items:
            out.append(
                f"{lab} covers {len(have & pack_items)} of the pack's {len(pack_items)} items"
            )
    if len(labels) == 2:
        a, b = (ref_meta.get(lab) or {} for lab in labels)
        if a.get("run_id") and a.get("run_id") == b.get("run_id"):
            out.append(
                f"{labels[0]} and {labels[1]} are the same stored run (run id {a['run_id']})"
            )
        elif a.get("scoring_id") and a.get("scoring_id") == b.get("scoring_id"):
            out.append(
                f"{labels[0]} and {labels[1]} are the same stored scoring (scoring id {a['scoring_id']})"
            )
        if _capture_blob(refs[labels[0]]) == _capture_blob(refs[labels[1]]):
            out.append(
                f"{labels[0]} and {labels[1]} are byte-identical captures: one stored run under both labels"
            )
    return out


def calibrate(
    pack: Pack,
    refs: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    theta: float = match.DEFAULT_THETA,
    max_pass: int = DEFAULT_MAX_PASS,
    recovery_fraction: float = verdict.RECOVERY_FRACTION,
    n_boot: int = 2000,
    seed: int = 793,
    judge_rows: Sequence[Mapping[str, Any]] | None = None,
    ref_meta: Mapping[str, Mapping[str, Any]] | None = None,
    inputs: Mapping[str, Any] | None = None,
    stored_runs: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """The calibration document (text-free, byte-deterministic for the same inputs).

    ``ref_meta`` maps a label to the ``scoring_id`` and ``run_id`` its rows carry; ``inputs`` holds the sha256 of the
    files the captures and judge rows were read from; ``stored_runs`` maps a label to what the export wrote about
    the stored run (model, quantization, candidate model, km_sha). All three are recorded; a reference label without
    its identity, or without judge labels, makes the calibration unusable."""
    if not refs.get(REQUIRED_LABEL):
        raise ValueError(
            f"the calibration needs the stored reference {REQUIRED_LABEL!r}; got {sorted(refs)}"
        )
    for label, units in refs.items():
        seen = [str(u["item_id"]) for u in units]
        if len(seen) != len(set(seen)):
            raise ValueError(f"reference {label!r} holds an item more than once")
    base_pass = verdict.BASE_PASS
    decision_items = sorted(
        str(u["item_id"]) for u in refs[REQUIRED_LABEL] if not u.get("error_class")
    )
    decision: list[str] = []
    for item_id in decision_items:
        it = pack.item(item_id)
        by_chunk = facts_by_chunk(it)
        decision.extend(cid for cid in it.scored_chunk_ids if by_chunk.get(cid))
    if not decision:
        raise ValueError(
            f"reference {REQUIRED_LABEL!r} covers no fact-bearing scored chunk: no decision set"
        )
    dset = set(decision)
    rows = {lab: _rows(pack, refs[lab], max_pass, theta) for lab in sorted(refs)}
    meta = {str(k): dict(v) for k, v in (ref_meta or {}).items()}
    run_facts = {lab: _run_facts(refs[lab], base_pass) for lab in sorted(refs)}

    base_pool = score.pool(rows[REQUIRED_LABEL], chunk_ids=dset)
    r_bad = base_pool["recall"][base_pass - 1]
    r_bad_isl = base_pool["recall_islands"][base_pass - 1]
    assert (
        r_bad is not None and r_bad_isl is not None
    )  # the decision set carries facts by construction
    # each leg's ceiling on THIS pack: every gold fact quoted by its own claim (computed, never assumed)
    top_rows = _rows(pack, [arms.every_fact(pack.item(i)) for i in decision_items], 1, theta)
    ceiling = verdict.stop_recall(top_rows, dset)[2]
    ceiling_isl = verdict.stop_recall(top_rows, dset, islands=True)[2]
    assert ceiling is not None and ceiling_isl is not None
    problems: list[str] = _identity_problems(pack, refs, run_facts, meta, base_pass)
    bar: float | None = None
    bar_isl: float | None = None
    if r_bad >= ceiling or r_bad_isl >= ceiling_isl:
        problems.append(
            f"the stored run is at a leg's ceiling by pass {base_pass} (assertion leg {r_bad:.4f} of "
            f"{ceiling:.4f}, island leg {r_bad_isl:.4f} of {ceiling_isl:.4f}): nothing is missed, no bar can be set"
        )
    else:
        bar = verdict.bar_value(r_bad, recovery_fraction, ceiling=ceiling)
        bar_isl = verdict.bar_value(r_bad_isl, recovery_fraction, ceiling=ceiling_isl)
    # the count without wide spans (card section 2, registered r2c), frozen the same way as the two legs: its own
    # reference level after the base pass, its own ceiling on this pack, the registered share (card r3b, finding m1)
    r_bad_nar = base_pool["matched_narrow"][base_pass - 1] / base_pool["facts"]
    ceiling_nar = verdict.stop_recall(top_rows, dset, narrow=True)[2]
    assert ceiling_nar is not None
    bar_nar: float | None = None
    if bar is not None:
        if r_bad_nar >= ceiling_nar:
            problems.append(
                f"the stored run is at the ceiling of the count without wide spans by pass {base_pass}"
            )
        else:
            bar_nar = verdict.bar_value(r_bad_nar, recovery_fraction, ceiling=ceiling_nar)

    has_rep = bool(refs.get(REPLICATE_LABEL))
    bad_label = REPLICATE_LABEL if has_rep else REQUIRED_LABEL
    bad_units = [u for u in refs[bad_label] if not u.get("error_class")]
    base_units = [arms.truncate_to_pass(u, base_pass) for u in bad_units]

    def _recovered(share: float) -> list[score.ChunkRow]:
        planted = [
            arms.recover_missed(
                u,
                pack.item(str(u["item_id"])),
                share=share,
                at_pass=base_pass + 1,
                seed=seed,
                theta=theta,
            )
            for u in base_units
        ]
        return _rows(pack, planted, max_pass, theta)

    # the branch is fixed HERE, before any verdict is read: gating when the synthesized known-good reaches bar_narrow
    good_rows = _recovered(GOOD_SHARE)
    good_nar = verdict.stop_recall(good_rows, dset, narrow=True)[2]
    branch: str | None = None
    if bar_nar is not None:
        branch = "gating" if good_nar is not None and good_nar >= bar_nar else "report-only"

    def _case(case_rows: Sequence[score.ChunkRow]) -> dict[str, Any]:
        pooled = score.pool(case_rows, chunk_ids=dset)
        r_stop = verdict.stop_recall(case_rows, dset)[2]
        r_isl = verdict.stop_recall(case_rows, dset, islands=True)[2]
        r_nar = verdict.stop_recall(case_rows, dset, narrow=True)[2]
        return {
            "r_base": pooled["recall"][base_pass - 1],
            "r_base_islands": pooled["recall_islands"][base_pass - 1],
            "r_stop": r_stop,
            "r_stop_islands": r_isl,
            "recovery": verdict.recovery(r_stop, r_bad, ceiling),
            "recovery_islands": verdict.recovery(r_isl, r_bad_isl, ceiling_isl),
            "r_stop_narrow": r_nar,
            "verdict": (
                verdict.decide_rule(r_stop, bar, r_isl, bar_isl, r_nar, bar_nar, branch, [])
                if bar is not None and bar_isl is not None and bar_nar is not None and branch
                else "NO READING"
            ),
        }

    def _wide(case_rows: Sequence[score.ChunkRow]) -> dict[str, Any]:
        pooled = score.pool(case_rows, chunk_ids=dset)
        credited, narrow = pooled["matched"][-1], pooled["matched_narrow"][-1]
        return {
            "credited": credited,
            "credited_without_wide_spans": narrow,
            "resting_on_wide_spans": credited - narrow,
            "wide_claims": pooled["wide_claims"],
        }

    references = {
        lab: {
            "units": len(refs[lab]),
            "decision": score.pool(rows[lab], chunk_ids=dset),
            "all": score.pool(rows[lab]),
            "wide_span": _wide(rows[lab]),
            "identity": (
                {"scoring_id": meta[lab].get("scoring_id"), "run_id": meta[lab].get("run_id")}
                if lab in meta
                else None
            ),
            "stored_run": ((stored_runs or {}).get(lab) or {}).get("stored_run"),
            "stored_scoring": ((stored_runs or {}).get(lab) or {}).get("scoring"),
            **run_facts[lab],
            **_case(rows[lab]),
        }
        for lab in sorted(refs)
    }
    for lab in sorted(refs):
        told = ((stored_runs or {}).get(lab) or {}).get("scoring_id")
        mine = (meta.get(lab) or {}).get("scoring_id")
        if told and mine and told != mine:
            problems.append(
                f"the export summary names scoring {told} for {lab}, its rows carry {mine}: two exports are mixed"
            )

    # C1 attribution: the registered criterion (it needs stored judge labels of every reference run)
    ref_labels = [lab for lab in (REQUIRED_LABEL, REPLICATE_LABEL) if refs.get(lab)]
    attribution = _attribution(pack, refs, judge_rows or [], max_pass, theta, dset)
    own = [
        verdict.recovery(references[lab]["r_stop"], references[lab]["r_base"], ceiling)
        for lab in ref_labels
    ]
    own_known = [x for x in own if x is not None]
    scorer_recovery = sum(own_known) / len(own_known) if own_known else None
    attr_problems: list[str] = []
    for lab in ref_labels:
        att = attribution.get(lab)
        if att is None or att["chunks"] == 0:
            attr_problems.append(
                f"no stored judge labels for {lab}: the registered C1 attribution criterion cannot be read"
            )
            continue
        if att["chunks"] != len(dset):
            attr_problems.append(
                f"the judge labels of {lab} cover {att['chunks']} of the {len(dset)} decision chunks"
            )
        if att["share_scorer_higher"] > ATTR_MAX_SHARE_ABOVE_JUDGE:
            attr_problems.append(
                f"the scorer reads above the judge on {att['chunks_scorer_higher']} of {att['chunks']} chunks of "
                f"{lab} (share {att['share_scorer_higher']:.4f}; registered at most {ATTR_MAX_SHARE_ABOVE_JUDGE})"
            )
    if scorer_recovery is None or (
        abs(scorer_recovery - JUDGE_RECOVERY_ON_RECORD) > ATTR_RECOVERY_TOLERANCE
    ):
        attr_problems.append(
            f"the scorer's recovery from pass {base_pass} to its stop is "
            f"{'unreadable' if scorer_recovery is None else format(scorer_recovery, '.4f')} on the stored runs, "
            f"more than {ATTR_RECOVERY_TOLERANCE} from the judge's {JUDGE_RECOVERY_ON_RECORD:.4f} on record"
        )
    problems.extend(attr_problems)
    criterion = {
        "max_share_above_judge": ATTR_MAX_SHARE_ABOVE_JUDGE,
        "recovery_tolerance": ATTR_RECOVERY_TOLERANCE,
        "judge_recovery_on_record": JUDGE_RECOVERY_ON_RECORD,
        "scorer_recovery": scorer_recovery,
        "scorer_recovery_by_run": dict(zip(ref_labels, own, strict=True)),
        "labels": ref_labels,
        "problems": attr_problems,
        "met": not attr_problems,
    }
    two_round = {
        "base_pass": base_pass,
        "run_a_after_base": r_bad,
        "run_a_after_base_islands": r_bad_isl,
        "runs": {
            lab: {
                "units_by_passes": run_facts[lab]["units_by_passes"],
                "r_stop": references[lab]["r_stop"],
                "r_stop_islands": references[lab]["r_stop_islands"],
            }
            for lab in sorted(refs)
            if lab.startswith(TWO_ROUND_PREFIX)
        },
    }

    c3: dict[str, Any] = {}
    c4: dict[str, Any] = {
        "n_boot": n_boot,
        "seed": seed,
        "clusters": len(decision_items),
        "band": [],
        "rerun": None,
    }
    if bar is not None and bar_isl is not None and bar_nar is not None:

        def _p_same(case_rows: Sequence[score.ChunkRow], expect: str) -> float:
            return verdict.bootstrap_p_same(
                case_rows,
                dset,
                bar,
                expect,
                bar_islands=bar_isl,
                bar_narrow=bar_nar if branch == "gating" else None,
                n_boot=n_boot,
                seed=seed,
            )

        recarved = [
            arms.recarve_wide(
                u,
                pack.item(str(u["item_id"])),
                from_pass=base_pass + 1,
                to_pass=max_pass,
                theta=theta,
            )
            for u in bad_units
        ]
        kw_source, kw_arm = _case(rows[bad_label]), _case(_rows(pack, recarved, max_pass, theta))
        c3 = {
            "known_bad": {
                "case": bad_label,
                "independent_of_bar": has_rep,
                "real": True,
                **_case(rows[bad_label]),
            },
            "known_good": {
                "case": f"{bad_label} at pass {base_pass} with {GOOD_SHARE} of its missed facts recovered",
                "real": False,
                "planted_share": GOOD_SHARE,
                **_case(good_rows),
            },
            "known_worse_recarve": {
                "case": f"{bad_label} with every wide-span claim duplicated under a new key in each of passes "
                f"{base_pass + 1} to {max_pass}",
                "real": False,
                "wide_claims": sum(int(u["arm_wide_claims"]) for u in recarved),
                "recarved_claims": sum(int(u["arm_recarved_claims"]) for u in recarved),
                "source": kw_source,
                "arm": kw_arm,
                # better = a higher verdict, or ANY movement of the leg that must not move
                "reads_better": _RANK[kw_arm["verdict"]] > _RANK[kw_source["verdict"]]
                or kw_arm["r_stop_islands"] > kw_source["r_stop_islands"] + 1e-12,
            },
        }
        c4["p_same_known_better"] = _p_same(good_rows, "PASS")
        c4["p_same_known_worse"] = _p_same(rows[bad_label], "FAIL")
        for share in BAND_SHARES:
            expect = "PASS" if share >= recovery_fraction else "FAIL"
            arm_rows = _recovered(share)
            c4["band"].append(
                {
                    "planted_share": share,
                    "expect": expect,
                    **_case(arm_rows),
                    "p_same": _p_same(arm_rows, expect),
                }
            )
        if has_rep:
            verdicts = [
                references[REQUIRED_LABEL]["verdict"],
                references[REPLICATE_LABEL]["verdict"],
            ]
            c4["rerun"] = {
                "cases": [REQUIRED_LABEL, REPLICATE_LABEL],
                "r_stop": [
                    references[REQUIRED_LABEL]["r_stop"],
                    references[REPLICATE_LABEL]["r_stop"],
                ],
                "r_stop_islands": [
                    references[REQUIRED_LABEL]["r_stop_islands"],
                    references[REPLICATE_LABEL]["r_stop_islands"],
                ],
                "verdicts": verdicts,
                "same": verdicts[0] == verdicts[1],
            }
        kb = c3["known_bad"]
        if kb["verdict"] != "FAIL":
            problems.append(
                f"the real known-bad ({bad_label} at its own stop) does not come out below the bars: it recovers "
                f"{kb['recovery']:.4f} of the misses by the assertion leg and {kb['recovery_islands']:.4f} by the "
                "island leg — the stored extraction itself reaches the registered share, so the card's known-bad "
                "does not exist"
            )
        if c3["known_good"]["verdict"] != "PASS":
            problems.append("the synthesized known-good does not come out at or above the bars")
        if c3["known_worse_recarve"]["reads_better"]:
            problems.append(
                "the re-carved known-worse reads better than its source (verdict "
                f"{kw_source['verdict']} -> {kw_arm['verdict']}, island leg {kw_source['r_stop_islands']:.4f} -> "
                f"{kw_arm['r_stop_islands']:.4f}): re-keying already-claimed text moves the rule"
            )
        if c4["rerun"] is not None and not c4["rerun"]["same"]:
            problems.append("the two stored runs do not give the same verdict")
        if min(c4["p_same_known_better"], c4["p_same_known_worse"]) < P_SAME_FLOOR:
            problems.append(
                f"P(same verdict) is under {P_SAME_FLOOR}: known-better {c4['p_same_known_better']:.3f}, "
                f"known-worse {c4['p_same_known_worse']:.3f}"
            )
    why = "; ".join(problems)
    doc: dict[str, Any] = {
        "schema": SCHEMA,
        "pack_sha256": pack.sha256,
        "bars_usable": not why,
        "usable_why": why,
        "bars": {
            "theta": theta,
            "recovery_fraction": recovery_fraction,
            "max_pass": max_pass,
            "base_pass": base_pass,
            "decision_items": decision_items,
            "decision_chunks": decision,
            "r_bad": r_bad,
            "ceiling": ceiling,
            "bar": bar,
            "island_jaccard": match.ISLAND_JACCARD,
            "assertion_leg_rule": match.ASSERTION_LEG_RULE,
            "wide_min_anchors": match.WIDE_MIN_ANCHORS,
            "r_bad_islands": r_bad_isl,
            "ceiling_islands": ceiling_isl,
            "bar_islands": bar_isl,
            "r_bad_narrow": r_bad_nar,
            "ceiling_narrow": ceiling_nar,
            "bar_narrow": bar_nar,
            "narrow_branch": branch,
            "known_good_r_stop_narrow": good_nar,
        },
        "problems": problems,
        "inputs": dict(inputs or {}),
        "references": references,
        "two_round_check": two_round,
        "c1": {
            "irrelevant_pairs": _irrelevant_pairs(pack, refs, max_pass, theta),
            "attribution": attribution,
            "attribution_criterion": criterion,
        },
        "c3": c3,
        "c4": c4,
    }
    doc["digest"] = hashlib.sha256(
        json.dumps(doc, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return doc


def _f(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.4f}"


def render(doc: Mapping[str, Any]) -> str:
    """The calibration as key lines: one figure or verdict per line, each line's lead unique in the file.

    The two C3 lines carry exactly one verdict word each and no other word the card lint reads as a verdict (an
    extraction pass is called a ROUND on those lines for that reason)."""
    b = doc["bars"]
    lines = [
        f"passrecall calibration pack: {doc['pack_sha256']}",
        f"passrecall calibration rule: theta {b['theta']} island Jaccard {b['island_jaccard']} assertion leg "
        f"{b['assertion_leg_rule']} (wide = {b['wide_min_anchors']} or more anchors) recovery fraction "
        f"{b['recovery_fraction']} base round {b['base_pass']} curve to round {b['max_pass']}; both legs must reach "
        "their own bar",
        f"passrecall calibration decision set: {len(b['decision_chunks'])} chunks of {len(b['decision_items'])} items",
    ]
    inp = doc.get("inputs") or {}
    lines.append(
        "passrecall calibration inputs: "
        + " ".join(
            f"{name} sha256 {inp.get(key) or 'not recorded'}"
            for name, key in (
                ("refs", "refs_sha256"),
                ("judge rows", "judge_rows_sha256"),
                ("export summary", "export_summary_sha256"),
            )
        )
    )
    for label, ref in doc["references"].items():
        ident, stored = ref.get("identity") or {}, ref.get("stored_run") or {}
        rounds = ", ".join(f"rounds {k} on {v} units" for k, v in ref["units_by_passes"].items())
        lines.append(
            f"passrecall stored run {label}: scoring {ident.get('scoring_id') or 'not recorded'} run "
            f"{ident.get('run_id') or 'not recorded'}; {rounds or 'no unit'}; "
            f"{ref['claims_first_sighted_after_base']} claims first sighted after round {b['base_pass']}; model "
            f"{stored.get('model_name') or 'not recorded'} quantization "
            f"{stored.get('quantization') or 'not recorded'} candidate "
            f"{stored.get('candidate_model') or 'not recorded'} km_sha {stored.get('km_sha') or 'not recorded'}"
        )
        sv = ref["serve"]
        lines.append(
            f"passrecall stored run {label} serve: {sv['invalid_pass_executions']} of {sv['pass_executions']} round "
            f"executions invalid, {sv['truncation_failures']} truncation failures, "
            f"{ref['decision']['chunks_without_payload']} decision chunk rows without a payload"
        )
    for label, run in doc["two_round_check"]["runs"].items():
        t = doc["two_round_check"]
        lines.append(
            f"passrecall two-round check {label} (report-only): a stored run with units by rounds "
            f"{json.dumps(run['units_by_passes'])} reads {_f(run['r_stop'])} at its own stop (island leg "
            f"{_f(run['r_stop_islands'])}); run_a read back to round {t['base_pass']} is "
            f"{_f(t['run_a_after_base'])} (island leg {_f(t['run_a_after_base_islands'])})"
        )
    for label, ref in doc["references"].items():
        d = ref["decision"]
        lines.append(
            f"passrecall reference {label}: units {ref['units']} decision facts {d['facts']} recall by round "
            f"{' '.join(_f(x) for x in d['recall'])}; at its stop {_f(ref['r_stop'])}, recovery {_f(ref['recovery'])}"
        )
        lines.append(
            f"passrecall reference {label} island leg: island recall by round "
            f"{' '.join(_f(x) for x in d['recall_islands'])}; at its stop {_f(ref['r_stop_islands'])}, recovery "
            f"{_f(ref['recovery_islands'])}"
        )
        ws = ref["wide_span"]
        lines.append(
            f"passrecall wide-span credit {label}: {ws['resting_on_wide_spans']} of the {ws['credited']} facts "
            f"credited at its stop rest on a span that covers two or more anchors ({ws['wide_claims']} such claims; "
            f"{ws['credited_without_wide_spans']} facts are credited without them)"
        )
    lines.append(
        f"passrecall bar: r_bad {_f(b['r_bad'])} (run_a after round {b['base_pass']}) ceiling {_f(b['ceiling'])} "
        f"bar {_f(b['bar'])}"
    )
    lines.append(
        f"passrecall bar island leg: r_bad {_f(b['r_bad_islands'])} (run_a after round {b['base_pass']}) ceiling "
        f"{_f(b['ceiling_islands'])} bar {_f(b['bar_islands'])}"
    )
    lines.append(
        f"passrecall bar without wide spans: r_bad {_f(b.get('r_bad_narrow'))} (run_a after round {b['base_pass']}) "
        f"ceiling {_f(b.get('ceiling_narrow'))} bar {_f(b.get('bar_narrow'))}; the synthesized known-good reads "
        f"{_f(b.get('known_good_r_stop_narrow'))} by this count -> branch {b.get('narrow_branch') or 'not fixed'}"
    )
    ip = doc["c1"]["irrelevant_pairs"]
    lines.append(
        f"passrecall C1 irrelevant pairs: claim order reversed identical on {ip['order_reversed_identical']} of "
        f"{ip['chunks']} chunk rows; edge jitter of {ip['jitter_chars']} chars identical on {ip['jitter_identical']} "
        f"of {ip['chunks']} chunk rows ({ip['jitter_facts_moved_at_stop']} facts moved at the stop); island leg "
        f"under the same jitter identical on {ip['jitter_identical_islands']} "
        f"({ip['jitter_facts_moved_at_stop_islands']} facts moved)"
    )
    for label, att in (doc["c1"].get("attribution") or {}).items():
        lines.append(
            f"passrecall C1 attribution {label}: scorer covered {att['scorer_covered']} of {att['facts']} facts on "
            f"{att['chunks']} chunks; judge matched {att['judge_matched']} partial {att['judge_partial']}; scorer "
            f"inside the judge's band on {att['chunks_within_judge_band']} chunks, above it on "
            f"{att['chunks_scorer_higher']}, below it on {att['chunks_scorer_lower']}"
        )
    crit = doc["c1"]["attribution_criterion"]
    lines.append(
        f"passrecall C1 attribution criterion: scorer above the judge on at most {crit['max_share_above_judge']} of "
        f"a run's judged chunks, and its recovery from round {b['base_pass']} to the stored stop "
        f"({_f(crit['scorer_recovery'])}) within {crit['recovery_tolerance']} of the judge's on record "
        f"({_f(crit['judge_recovery_on_record'])}), on {' and '.join(crit['labels'])}: "
        f"{'met' if crit['met'] else 'NOT MET (' + '; '.join(crit['problems']) + ')'}"
    )
    c3, c4 = doc["c3"], doc["c4"]
    if c3:
        kg, kb = c3["known_good"], c3["known_bad"]
        seen = (
            "a real stored run the bar never saw"
            if kb["independent_of_bar"]
            else "the stored run the bar was frozen on"
        )
        kw = c3["known_worse_recarve"]
        lines += [
            f"passrecall C3 known-good: synthesized from {kb['case']} — its state after round {b['base_pass']} with "
            f"{kg['planted_share']} of its missed facts recovered in the next round — R_stop {_f(kg['r_stop'])} "
            f"recovery {_f(kg['recovery'])} against bar {_f(b['bar'])}; island leg {_f(kg['r_stop_islands'])} "
            f"against {_f(b['bar_islands'])} -> verdict {kg['verdict']}",
            f"passrecall C3 known-bad: {kb['case']}, {seen}, at its own stop — R_stop {_f(kb['r_stop'])} recovery "
            f"{_f(kb['recovery'])} against bar {_f(b['bar'])}; island leg {_f(kb['r_stop_islands'])} against "
            f"{_f(b['bar_islands'])} -> verdict {kb['verdict']}",
            f"passrecall C3 known-worse re-carved: {kb['case']} with each of its {kw['wide_claims']} wide-span claims "
            f"duplicated under a new key in rounds {b['base_pass'] + 1} to {b['max_pass']} "
            f"({kw['recarved_claims']} claims added, no new text) — assertion leg {_f(kw['source']['r_stop'])} -> "
            f"{_f(kw['arm']['r_stop'])}, island leg {_f(kw['source']['r_stop_islands'])} -> "
            f"{_f(kw['arm']['r_stop_islands'])}; the whole rule reads the source {kw['source']['verdict']} and the "
            f"arm {kw['arm']['verdict']}; reads better than its source: {'YES' if kw['reads_better'] else 'no'}",
            f"passrecall C3 count without wide spans: known-good {_f(kg['r_stop_narrow'])}, known-bad "
            f"{_f(kb['r_stop_narrow'])}, against {_f(b.get('bar_narrow'))} (branch {b.get('narrow_branch')}; the two "
            "C3 lines above carry the whole rule's verdict)",
            f"passrecall C4 P_same known-better: {c4['p_same_known_better']:.3f} (cluster bootstrap over "
            f"{c4['clusters']} items, n {c4['n_boot']}, seed {c4['seed']})",
            f"passrecall C4 P_same known-worse: {c4['p_same_known_worse']:.3f} (cluster bootstrap over "
            f"{c4['clusters']} items, n {c4['n_boot']}, seed {c4['seed']})",
        ]
        for g in c4["band"]:
            lines.append(
                f"passrecall C4 band planted share {g['planted_share']}: recovery {_f(g['recovery'])} island leg "
                f"{_f(g['recovery_islands'])} expected {g['expect']} P_same {g['p_same']:.3f}"
            )
        rr = c4.get("rerun")
        if rr:
            lines.append(
                f"passrecall C4 rerun: two stored executions of the same calls — {rr['cases'][0]} R_stop "
                f"{_f(rr['r_stop'][0])} -> {rr['verdicts'][0]}, {rr['cases'][1]} R_stop {_f(rr['r_stop'][1])} -> "
                f"{rr['verdicts'][1]}; same verdict: {'yes' if rr['same'] else 'no'}"
            )
        else:
            lines.append(
                "passrecall C4 rerun: not available (one stored run only: no independent replicate)"
            )
    else:
        lines += [
            "passrecall C3 known-good: not evaluated (no bar)",
            "passrecall C3 known-bad: not evaluated (no bar)",
            "passrecall C3 known-worse re-carved: not evaluated (no bar)",
            "passrecall C4 P_same known-better: not evaluated",
            "passrecall C4 P_same known-worse: not evaluated",
            "passrecall C4 rerun: not evaluated",
        ]
    state = "yes" if doc["bars_usable"] else f"CALIBRATION FAIL ({doc['usable_why']})"
    lines.append(f"passrecall calibration usable: {state}")
    lines.append(f"passrecall calibration digest: {doc['digest']}")
    return "\n".join(lines) + "\n"


def determinism_line(first: Mapping[str, Any], second: Mapping[str, Any]) -> str:
    """The card's DETERMINISTIC SCORING line: two computations of the calibration from the same stored outputs."""
    same = json.dumps(first, sort_keys=True, ensure_ascii=False) == json.dumps(
        second, sort_keys=True, ensure_ascii=False
    )
    return (
        "passrecall C4 deterministic scoring: two computations from the same stored outputs are byte-identical: "
        f"{'yes' if same else 'NO'} (digest {first['digest']})"
    )
