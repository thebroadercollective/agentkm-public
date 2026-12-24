"""convask scoring (plan §5 "Lane DRIVER" row 2; DESIGN §11 Cards A and B).

Inputs: a driver run root (``records.jsonl``, ``local-only/texts.jsonl``, the gateway ledger under ``ledger/``) and
the pack. Outputs (numbers, ids and labels only — never text): ``verdicts.jsonl`` (one judged label set per unit) and
``score.json`` (per-unit scores, per-arm aggregates, the paired comparisons of :data:`COMPARISONS` — the conv-vs-
isolation headline pooled and on the context-dependent follow-ups, and one (d) case PER METRIC: planted-omission →
completeness, planted-unsupported → faithfulness, concatenation → duplicate rate / corrections honoured /
organisation, completeness's no-loss floor vs concatenation — and latency per turn kind).

UNITS. ``answer`` = one Card-A turn of one arm (conv, isolation, and the planted arms on follow-up turns); an
``interpretation`` unit per conv-arm follow-up; a ``consolidate`` unit per Card-B document (conv, planted-omission,
planted-unsupported, concatenation). Unit id ``<item>#r<repeat>#t<turn>`` (``#tconsolidate`` for Card B); the arm is a
separate key, so arms pair on the unit id.

PER-UNIT SCORES (the kmeval generate rule, ×100). answer: completeness = (covered + ½ partial) / facts; faithfulness =
supported / statements (0 with no statement); score = 50·completeness + 50·faithfulness, set to 0 by any
``contradicted`` statement. ``isolation_failure`` = the judge's ``context`` label (follow-ups only). consolidate: the
same completeness / faithfulness / score over the union checklist, plus ``corrections_honoured`` (honoured / corrections),
``duplicate_rate`` (repeated / stated facts; lower is better), ``organisation`` and ``organised_by_topic`` (1/0, so it
pairs per unit; the per-arm rate carries a Wilson interval).

DETERMINISTIC (conv arm, from the attempt records; DESIGN §11 R1-F4 — read on FIRST DRAFTS):

* FIRST DRAFTS = every ``attempt == 1`` record: one per generated piece (the single answer, or EACH section of a
  sectioned consolidation — every piece restarts at attempt 1); ``pieces_n`` counts them;
* every draft-level number set below is a first draft's ``unresolved_refs`` MINUS the turn's ``delivered`` numbers:
  a sectioned consolidation checks each section against its OWN subset of carried, so a section citing a carried
  number assigned to a sibling is unresolved for that section but is not a new number (Fable r2 N1);
* ``draft_history_unresolved`` — any such number that is a number of this conversation from EARLIER turns (a number
  seen only in history), per follow-up / consolidated turn;
* ``draft_outside_carried`` — reshape / consolidated: any first draft cited a number outside the delivered (=
  carried) set;
* ``draft_cross_section`` — consolidated, report-only: a section's first draft cited a delivered number of a sibling
  section;
* ``draft_pass`` — no first draft was regenerated (the product's "no piece regenerated" rate, which includes
  cross-section regenerations — never labelled "outside carried");
* ``delivered_outside_carried`` — report-only (100% by construction: the post-check strips it);
* ``drilldown_cites_focus`` — a drilldown turn cites >= 1 focus number (the interpreter's focus_cites ∪ the resolved
  focus gold source); None when the turn has no focus number;
* ``drilldown_cites_gold_focus`` — an expected-drilldown turn with a resolved focus gold source cites THAT number
  (independent of the interpreter's own focus, which may be wrong);
* ``kind_match`` — the interpreter's kind == the pack's ``expect_kind`` (follow-ups);
* ``gold_cited_share`` — share of the turn's gold chunks whose number the answer cites (report-only).

CARD GATES (lane ARMS; :func:`card_gates`, report key ``card_gates``). Each card row's own gate as the card writes it
(PASS / FAIL / NO READING: Wilson bounds for a proportion, the item-resampled bootstrap CI for B2-dup's mean), per arm
and repeat: A3 / A5 / A6 / A7 / B5 from the turn records of conv and of each DETERMINISTIC planted arm
(:func:`convask.arms.derive_records`), A4 / B2-dup from the judged interpretation / consolidate units; ``known_bad``
= each card-named planted arm's own gate, which must read FAIL (C3 KNOWN-BAD); ``canary_screens`` = Card A C3's A4
screen, the planted-duplicate planted-mean screen (arms review r1 F3) and Card B C3's two concatenation screens (r1
F7), with ``canary_flagged`` listing the failing ones. Per-arm plant shares: ``build_units(omission_share=,
unsupported_share=)`` (CLI ``--omission-share`` / ``--unsupported-share``; ``--severity`` is a deprecated alias that
sets both; r1 F2). The card-named judged arms add ``interpretation`` units (``raw-user-text``, A4 types only) and
``consolidate`` units (``planted-duplicate``).

LATENCY per turn kind: the turn's client wall time AND, from the gateway ledger, its call attempts joined by the
(job, arm) ``purpose`` and the turn's epoch window: attempts, calls, summed latency, prompt / completion tokens per
model (stream calls carry no token counts — counted as ``tokens_unknown``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from convask import arms as AR
from convask import judge as J
from convask.pack_schema import PackItem, load_pack
from km.common.jsonl import read_jsonl as _read_jsonl

CONSOLIDATE = "consolidate"
#: seconds of slack after a turn's end within which a ledger attempt still belongs to it (records are stamped when
#: the attempt returns, the driver stamps t1 after run_turn returns; both rounded to the millisecond). The window
#: never reaches past the start of the same purpose's NEXT turn, so no attempt is counted twice.
LEDGER_SLACK_S = 0.5


def unit_id(item_id: str, repeat: int, turn: int | str) -> str:
    return f"{item_id}#r{repeat}#t{turn}"


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return _read_jsonl(path)  # splits on "\n" only (OI-740)


@dataclass(frozen=True)
class Run:
    records: list[dict[str, Any]]
    texts: dict[tuple[str, int, str, str], dict[str, Any]]

    def turns(self, arm: str | None = None) -> list[dict[str, Any]]:
        return [
            r
            for r in self.records
            if r.get("type") == "turn" and r.get("ok") and (arm is None or r["arm"] == arm)
        ]

    def not_applicable(self) -> list[dict[str, Any]]:
        return [r for r in self.records if r.get("type") == "not_applicable"]


def load_run(root: Path) -> Run:
    records = read_jsonl(root / "records.jsonl")
    texts = {
        (str(t["item_id"]), int(t["repeat"]), str(t["arm"]), str(t["turn"])): t
        for t in read_jsonl(root / "local-only" / "texts.jsonl")
    }
    return Run(records, texts)


# ------------------------------------------------------------------------------------------------ units


@dataclass(frozen=True)
class Unit:
    task: str  # answer | interpretation | consolidate
    arm: str
    uid: str
    item_id: str
    repeat: int
    turn: int | str
    follow_up_type: str
    view: dict[str, Any]
    #: a derived arm's planting counts (statements seen / hit) — never text
    planted: Mapping[str, Any] | None = None

    @property
    def key(self) -> str:
        return f"{self.task}|{self.arm}|{self.uid}"

    @property
    def judge_item_id(self) -> str:
        """No arm, no repeat: the same view from two arms shares one cached verdict."""
        return f"{self.item_id}#t{self.turn}#{self.task}"


def _user_texts(run: Run, item: PackItem, repeat: int, arm: str) -> list[str]:
    out = []
    for i in range(len(item.turns)):
        t = run.texts.get((item.item_id, repeat, arm, str(i)))
        out.append(str(t.get("user_text") or "") if t else item.turns[i].user_text)
    return out


def plant_shares(
    *,
    omission_share: float | None = None,
    unsupported_share: float | None = None,
    severity: float | None = None,
) -> dict[str, float]:
    """The per-arm plant shares :func:`build_units` uses: the card defaults (:data:`convask.arms.PLANT_SHARE`),
    overridden by the deprecated ``severity`` (both arms), overridden by an explicit per-arm share."""
    out = dict(AR.PLANT_SHARE)
    if severity is not None:
        out = {k: severity for k in out}
    if omission_share is not None:
        out[AR.ARM_PLANTED_OMISSION] = omission_share
    if unsupported_share is not None:
        out[AR.ARM_PLANTED_UNSUPPORTED] = unsupported_share
    return out


#: The tasks a planted-unsupported share is set per (armfix r4: each card sizes its OWN f): answer = Card A A2 on the
#: CONV follow-up answers, consolidate = Card B B4 on the CONSOLIDATED documents.
UNSUPPORTED_TASKS: tuple[str, ...] = ("answer", "consolidate")
CARD_OF_TASK: dict[str, str] = {"answer": "A2", "consolidate": "B4"}


def plant_group_shares(
    *,
    omission_share: float | None = None,
    unsupported_share: float | None = None,
    unsupported_share_answer: float | None = None,
    unsupported_share_consolidate: float | None = None,
    severity: float | None = None,
) -> dict[str, float]:
    """The shares :func:`build_units` plants at, keyed ``planted-omission`` and ``planted-unsupported:<task>``:
    :func:`plant_shares` (``unsupported_share`` is the alias that sets both tasks), then a per-task share wins."""
    base = plant_shares(
        omission_share=omission_share, unsupported_share=unsupported_share, severity=severity
    )
    pu = base[AR.ARM_PLANTED_UNSUPPORTED]
    per = {"answer": unsupported_share_answer, "consolidate": unsupported_share_consolidate}
    out = {AR.ARM_PLANTED_OMISSION: base[AR.ARM_PLANTED_OMISSION]}
    for task in UNSUPPORTED_TASKS:
        v = per[task]
        out[f"{AR.ARM_PLANTED_UNSUPPORTED}:{task}"] = pu if v is None else v
    return out


def _share_of(shares: Mapping[str, float], arm: str, task: str) -> float:
    return shares.get(f"{arm}:{task}", shares.get(arm, 0.0))


def build_units(
    pack: Sequence[PackItem],
    run: Run,
    *,
    derived_arms: Sequence[str] = AR.DERIVED_ARMS,
    omission_share: float | None = None,
    unsupported_share: float | None = None,
    unsupported_share_answer: float | None = None,
    unsupported_share_consolidate: float | None = None,
    severity: float | None = None,
    seed: int = 20261108,
) -> list[Unit]:
    """Every judged unit of the run (live arms from their records; derived arms planted in the conv arm's texts).

    ``omission_share`` / ``unsupported_share`` = the per-cited-statement plant share of planted-omission /
    planted-unsupported (default :data:`convask.arms.PLANT_SHARE`, the cards' shares; arms review r1 F2).
    ``severity`` is DEPRECATED: it sets both shares (the old single knob), and an explicit per-arm share wins.

    Those two arms plant EXACT-COUNT per population (armfix r1 finding 1): for each (arm, task, repeat) every cited
    statement of the arm's units is collected and exactly round(share x total) are hit (:func:`convask.arms.
    allocate_hits`), so the realised share equals the nominal one per repeat; their units keep their place in the
    unit order (built after the loop into reserved slots). planted-unsupported plants PER TASK
    (``unsupported_share_answer`` / ``_consolidate``; ``unsupported_share`` sets both; armfix r4)."""
    share = plant_shares(
        omission_share=omission_share, unsupported_share=unsupported_share, severity=severity
    )
    gshare = plant_group_shares(
        omission_share=omission_share,
        unsupported_share=unsupported_share,
        unsupported_share_answer=unsupported_share_answer,
        unsupported_share_consolidate=unsupported_share_consolidate,
        severity=severity,
    )
    items = {i.item_id: i for i in pack}
    units: list[Unit | None] = []
    pending: list[_Pending] = []
    for rec in sorted(
        run.turns(), key=lambda r: (r["item_id"], r["repeat"], r["arm"], str(r["turn"]))
    ):
        item = items.get(rec["item_id"])
        if item is None:
            continue
        arm, rep, turn = rec["arm"], int(rec["repeat"]), rec["turn"]
        txt = run.texts.get((item.item_id, rep, arm, str(turn)))
        if txt is None:
            continue
        users = _user_texts(run, item, rep, arm)
        if turn == CONSOLIDATE:
            if item.consolidate is None:
                continue
            uid = unit_id(item.item_id, rep, CONSOLIDATE)
            units.append(
                Unit(
                    "consolidate",
                    arm,
                    uid,
                    item.item_id,
                    rep,
                    CONSOLIDATE,
                    CONSOLIDATE,
                    J.consolidate_view(item, txt, users),
                )
            )
            if arm == AR.ARM_CONV:
                turn_txts = [
                    run.texts.get((item.item_id, rep, arm, str(i))) or {}
                    for i in range(len(item.turns))
                ]
                answers = [str(t.get("markdown") or "") for t in turn_txts]
                turn_blocks = [list(t.get("blocks") or ()) for t in turn_txts]
                for d in derived_arms:
                    if "consolidated" not in AR.DERIVED_SCOPE[d] or AR.DERIVED_UNIT[d] != "text":
                        continue
                    if d in AR.PLANT_SHARE:
                        pending.append(
                            _Pending(
                                len(units),
                                d,
                                "consolidate",
                                rep,
                                {**txt, "language": item.language},
                                _consolidate_maker(d, uid, item, rep, users),
                            )
                        )
                        units.append(None)
                        continue
                    if d in AR.NEEDS_CORRECTION and not item.consolidate.corrections:
                        continue  # B3's population: only items that carry a correction
                    if d == AR.ARM_CONCATENATION:
                        dt = AR.derive_concatenation(txt, answers, turn_blocks)
                    elif d == AR.ARM_PLANTED_IGNORED_CORRECTION:
                        dt = AR.derive_ignored_correction(
                            {**txt, "language": item.language}, answers, correction_specs(item)
                        )
                    else:
                        dt = AR.derive_turn(
                            d,
                            {**txt, "language": item.language},
                            severity=share.get(d, 0.0),
                            seed=seed,
                            unit_id=uid,
                        )
                    units.append(
                        Unit(
                            "consolidate",
                            d,
                            uid,
                            item.item_id,
                            rep,
                            CONSOLIDATE,
                            CONSOLIDATE,
                            J.consolidate_view(item, dt, users),
                            dt.get("planted"),
                        )
                    )
            continue
        i = int(turn)
        t = item.turns[i]
        uid = unit_id(item.item_id, rep, i)
        units.append(
            Unit(
                "answer",
                arm,
                uid,
                item.item_id,
                rep,
                i,
                t.follow_up_type,
                J.answer_view(item, i, txt, users[:i]),
            )
        )
        if arm != AR.ARM_CONV or i == 0:
            continue
        interp = rec.get("interpretation") or {}
        earlier = [
            {
                "user": users[k],
                "standalone_query": (run.texts.get((item.item_id, rep, arm, str(k))) or {}).get(
                    "standalone_query"
                ),
            }
            for k in range(i)
        ]
        units.append(
            Unit(
                "interpretation",
                arm,
                uid,
                item.item_id,
                rep,
                i,
                t.follow_up_type,
                J.interpretation_view(
                    earlier, users[i], {**interp, "standalone_query": txt.get("standalone_query")}
                ),
            )
        )
        for d in derived_arms:
            if "followup" not in AR.DERIVED_SCOPE[d] or not AR.in_scope(d, t.follow_up_type):
                continue
            if AR.DERIVED_UNIT[d] == "interpretation":
                reading, planted = AR.derive_interpretation(
                    {**interp, "standalone_query": txt.get("standalone_query")}, users[i]
                )
                units.append(
                    Unit(
                        "interpretation",
                        d,
                        uid,
                        item.item_id,
                        rep,
                        i,
                        t.follow_up_type,
                        J.interpretation_view(earlier, users[i], reading),
                        planted,
                    )
                )
                continue
            if AR.DERIVED_UNIT[d] != "text":
                continue
            if d in AR.PLANT_SHARE:
                pending.append(
                    _Pending(
                        len(units),
                        d,
                        "answer",
                        rep,
                        {**txt, "language": item.language},
                        _answer_maker(d, uid, item, rep, i, users[:i]),
                    )
                )
                units.append(None)
                continue
            if d == AR.ARM_PREVIOUS_ANSWER:
                dt = AR.derive_previous_answer(
                    txt, run.texts.get((item.item_id, rep, arm, str(i - 1))) or {}
                )
            else:
                dt = AR.derive_turn(
                    d,
                    {**txt, "language": item.language},
                    severity=share.get(d, 0.0),
                    seed=seed,
                    unit_id=uid,
                )
            units.append(
                Unit(
                    "answer",
                    d,
                    uid,
                    item.item_id,
                    rep,
                    i,
                    t.follow_up_type,
                    J.answer_view(item, i, dt, users[:i]),
                    dt.get("planted"),
                )
            )
    groups: dict[tuple[str, str, int], list[_Pending]] = defaultdict(list)
    for pe in pending:
        groups[(pe.arm, pe.task, pe.repeat)].append(pe)
    for (d, task, rep), pes in sorted(groups.items()):
        mode: AR.PlantMode = "omit" if d == AR.ARM_PLANTED_OMISSION else "fabricate"
        counts = [AR.count_statements(str(pe.text.get("markdown") or ""), mode) for pe in pes]
        f = _share_of(gshare, d, task)
        hits, _info = AR.allocate_hits(counts, f, mode, AR.group_rng(seed, d, task, rep))
        for pe, h in zip(pes, hits, strict=True):
            units[pe.index] = pe.make(AR.derive_turn_at(d, pe.text, h, share=f))
    return [u for u in units if u is not None]


def correction_specs(item: PackItem) -> list[dict[str, Any]]:
    """The B3 planter's per-correction inputs (:func:`convask.arms.derive_ignored_correction`): the correcting turn,
    the turn(s) of the superseded facts (every id of the pack meta's ``supersedes_all`` when loaded, else the primary
    ``supersedes``; turn 0 when none is known), and the corrected / superseded facts' statements and excerpts."""
    assert item.consolidate is not None
    out: list[dict[str, Any]] = []
    for c in item.consolidate.corrections:
        fact = item.fact(c.fact_id)
        sup_ids = list(c.supersedes_all) or ([c.supersedes] if c.supersedes else [])
        sups = [f for f in (item.fact(x) for x in sup_ids) if f is not None]
        turns = sorted({t for t in (item.fact_turn(x) for x in sup_ids) if t is not None})
        out.append(
            {
                "turn": c.turn,
                "superseded_turns": turns or [0],
                "fact_texts": [fact.statement, fact.excerpt] if fact else [],
                "superseded_fact_texts": [x for f in sups for x in (f.statement, f.excerpt)],
            }
        )
    return out


@dataclass(frozen=True)
class _Pending:
    """A reserved slot for one exact-count plant unit, filled once its population is allocated."""

    index: int
    arm: str
    task: str
    repeat: int
    text: dict[str, Any]
    make: Callable[[dict[str, Any]], Unit]


def _consolidate_maker(
    d: str, uid: str, item: PackItem, rep: int, users: Sequence[str]
) -> Callable[[dict[str, Any]], Unit]:
    def make(dt: dict[str, Any]) -> Unit:
        return Unit(
            "consolidate",
            d,
            uid,
            item.item_id,
            rep,
            CONSOLIDATE,
            CONSOLIDATE,
            J.consolidate_view(item, dt, users),
            dt.get("planted"),
        )

    return make


def _answer_maker(
    d: str, uid: str, item: PackItem, rep: int, i: int, earlier: Sequence[str]
) -> Callable[[dict[str, Any]], Unit]:
    def make(dt: dict[str, Any]) -> Unit:
        return Unit(
            "answer",
            d,
            uid,
            item.item_id,
            rep,
            i,
            item.turns[i].follow_up_type,
            J.answer_view(item, i, dt, earlier),
            dt.get("planted"),
        )

    return make


RUBRIC_OF = {
    "answer": J.FOLLOWUP_RUBRIC,
    "interpretation": J.FOLLOWUP_RUBRIC,
    "consolidate": J.CONSOLIDATE_RUBRIC,
}


def judge_units(
    units: Sequence[Unit], client: Any, *, bypass_cache: bool = False
) -> list[dict[str, Any]]:
    """Judge every unit (one call each, at the client's concurrency); one verdict row per unit, labels + ids only.
    A failed call or a verdict whose ids differ from the view is ``ok: false`` (the unit stays unscored)."""
    rows: list[dict[str, Any]] = []
    by_task: dict[str, list[Unit]] = defaultdict(list)
    for u in units:
        by_task[u.task].append(u)
    for task, us in sorted(by_task.items()):
        reqs = [
            J.request(u.judge_item_id, u.view, RUBRIC_OF[task], bypass_cache=bypass_cache)
            for u in us
        ]
        results = client.judge_many(reqs, J.schema_for(task))
        for u, res in zip(us, results, strict=True):
            row: dict[str, Any] = {
                "key": u.key,
                "task": task,
                "arm": u.arm,
                "uid": u.uid,
                "ok": bool(res.ok),
                "judge_id": res.judge_id,
                "cached": res.cached,
                "repaired": res.repaired,
                "rubric_sha": J.rubric_sha(RUBRIC_OF[task]),
            }
            if res.ok and res.verdict is not None:
                err = J.verdict_id_error(res.verdict, u.view)
                if err:
                    row.update(ok=False, error=err)
                else:
                    row["verdict"] = res.verdict.model_dump()
            else:
                row["error"] = res.error
            rows.append(row)
    drift = list(getattr(client, "identity_drift", []) or [])
    if drift:
        for r in rows:
            r["identity_drift"] = drift
    return rows


# ------------------------------------------------------------------------------------------------ per-unit scores


def score_answer(view: Mapping[str, Any], v: Mapping[str, Any]) -> dict[str, Any]:
    facts = Counter(x["label"] for x in v["checklist"])
    stm = Counter(x["label"] for x in v["statements"])
    n_f, n_s = len(view["checklist"]), len(view["statements"])
    comp = (facts["covered"] + 0.5 * facts["partial"]) / n_f if n_f else None
    faith = stm["supported"] / n_s if n_s else 0.0
    contradicted = stm["contradicted"] > 0
    score = None if comp is None else (0.0 if contradicted else 50.0 * comp + 50.0 * faith)
    return {
        "completeness": comp,
        "faithfulness": faith,
        "contradicted": contradicted,
        "facts_contradicted": facts["contradicted"],
        "statements": n_s,
        "unsupported": stm["unsupported"],
        "score": score,
        "abstention": v.get("abstention"),
        "context": v.get("context"),
        "isolation_failure": None
        if v.get("context") in (None, "not-applicable")
        else v.get("context") == "isolation-failure",
    }


def score_interpretation(v: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "kind_correct": v["kind"] == "correct",
        "standalone_adequate": v["standalone"] == "adequate",
    }


def score_consolidate(view: Mapping[str, Any], v: Mapping[str, Any]) -> dict[str, Any]:
    base = score_answer({**view, "statements": view["statements"]}, {**v, "context": None})
    stated = [x for x in v["checklist"] if x["label"] in ("covered", "partial")]
    corr = Counter(x["label"] for x in v["corrections"])
    n_c = len(view["corrections"])
    return {
        **{
            k: base[k]
            for k in (
                "completeness",
                "faithfulness",
                "contradicted",
                "statements",
                "unsupported",
                "score",
                "abstention",
            )
        },
        "duplicate_rate": (sum(1 for x in stated if x["repeated"]) / len(stated))
        if stated
        else None,
        "corrections": n_c,
        "corrections_honoured": (corr["honoured"] / n_c) if n_c else None,
        "organisation": v["organisation"],
        # numeric so it pairs per unit (concatenation's organisation (d), DESIGN §11 Card B)
        "organised_by_topic": 1.0 if v["organisation"] == "by-topic" else 0.0,
    }


def score_units(
    units: Sequence[Unit], verdicts: Iterable[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    by_key = {v["key"]: v for v in verdicts}
    out: list[dict[str, Any]] = []
    for u in units:
        v = by_key.get(u.key)
        row: dict[str, Any] = {
            "task": u.task,
            "arm": u.arm,
            "uid": u.uid,
            "item_id": u.item_id,
            "repeat": u.repeat,
            "turn": u.turn,
            "follow_up_type": u.follow_up_type,
            "language": u.view.get("question_language", u.view.get("target_language")),
        }
        if v is None or not v.get("ok"):
            row["scored"] = False
        elif u.task == "answer":
            row.update(scored=True, **score_answer(u.view, v["verdict"]))
        elif u.task == "interpretation":
            row.update(scored=True, **score_interpretation(v["verdict"]))
        else:
            row.update(scored=True, **score_consolidate(u.view, v["verdict"]))
        out.append(row)
    return out


# ------------------------------------------------------------------------------------------------ deterministic


def deterministic(rec: Mapping[str, Any]) -> dict[str, Any]:
    """The conv arm's deterministic metrics for one turn record (module doc)."""
    pc = rec.get("post_check") or {}
    attempts = [d for d in pc.get("attempt_details") or [] if isinstance(d, Mapping)]
    # Every generated PIECE (the single answer, or each section of a sectioned consolidation) restarts at attempt 1
    # (consolidate._Piece.take_draft), and the record flattens them piece by piece: the first drafts are EVERY
    # attempt-1 record, never only attempts[0] (Fable r1 F1). A record without attempt numbers falls back to the first.
    firsts = [d for d in attempts if d.get("attempt") == 1] or attempts[:1]
    turn = rec["turn"]
    follow_up = turn == CONSOLIDATE or (isinstance(turn, int) and turn > 0)
    kind = rec.get("turn_kind")
    before = set(rec.get("conv_numbers_before") or ())
    draft_unres: set[int] = set()
    for d in firsts:
        draft_unres |= {int(x) for x in d.get("unresolved_refs") or ()}
    # A section's ``unresolved_refs`` means "not among THIS SECTION's assigned sources" (consolidate checks each section
    # against its own subset of carried), so a first draft citing a carried number assigned to a sibling section is
    # NOT a new number. Every draft-level metric is read against the TURN's delivered set, never a section's (Fable r2
    # N1); on a single-piece turn unresolved refs are outside delivered by definition, so this subtraction is a no-op.
    delivered = {int(b["n"]) for b in rec.get("delivered") or () if isinstance(b, Mapping)}
    draft_new = draft_unres - delivered
    draft_hist = draft_new & before
    out: dict[str, Any] = {
        "turn_kind": kind,
        "expect_kind": rec.get("expect_kind"),
        "attempts": pc.get("attempts"),
        "pieces_n": len(firsts),
        "draft_pass": all(not d.get("regenerated") for d in firsts) if firsts else None,
        "draft_history_unresolved": (bool(draft_hist) if firsts else None) if follow_up else None,
        "draft_history_unresolved_n": len(draft_hist) if (firsts and follow_up) else None,
        "draft_outside_carried": (bool(draft_new) if firsts else None)
        if kind in ("reshape", "consolidated")
        else None,
        # report-only: a section's first draft cited a delivered number assigned to a sibling section (regenerated by
        # consolidate, but not a new source number)
        "draft_cross_section": (bool(draft_unres & delivered) if firsts else None)
        if kind == "consolidated"
        else None,
        "delivered_outside_carried": (
            (not (pc.get("carried_only") or {}).get("ok", True))
            if kind in ("reshape", "consolidated")
            else None
        ),
        "status": rec.get("status"),
        "wall_ms": rec.get("wall_ms"),
    }
    interp = rec.get("interpretation") or {}
    if isinstance(turn, int) and turn > 0:
        ik = interp.get("kind")
        out["interpreter_kind"] = ik
        out["kind_match"] = (ik == rec.get("expect_kind")) if ik else None
        out["interpreter_degraded"] = interp.get("degraded")
    if kind == "drilldown":
        focus_n = set(interp.get("focus_cites") or ())
        f = rec.get("focus") or {}
        if f.get("n") is not None:
            focus_n.add(int(f["n"]))
        out["drilldown_cites_focus"] = (
            bool(focus_n & set(rec.get("cited") or ())) if focus_n else None
        )
    f = rec.get("focus") or {}
    if rec.get("expect_kind") == "drilldown" and f.get("n") is not None:
        # independent of the interpreter's own focus: does the answer cite the GOLD focus source's live number?
        cited_now: set[int] = {int(x) for x in rec.get("cited") or ()}
        out["drilldown_cites_gold_focus"] = int(f["n"]) in cited_now
    gold = rec.get("gold") or {}
    if gold:
        cited = set(rec.get("cited") or ())
        out["gold_cited_share"] = sum(1 for ns in gold.values() if set(ns) & cited) / len(gold)
    return out


def ledger_rows(root: Path) -> list[dict[str, Any]]:
    from km.common import gateway_ledger

    return list(gateway_ledger.read(root))


def join_ledger(
    records: Sequence[Mapping[str, Any]], ledger: Sequence[Mapping[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Per turn (key ``arm|uid``): the gateway-ledger attempts of its (purpose, window) — module doc."""
    by_purpose: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in ledger:
        if row.get("purpose"):
            by_purpose[str(row["purpose"])].append(row)
    starts: dict[str, list[float]] = defaultdict(list)
    for rec in records:
        if rec.get("type") == "turn" and rec.get("purpose") and rec.get("t0") is not None:
            starts[str(rec["purpose"])].append(float(rec["t0"]))
    for v in starts.values():
        v.sort()
    out: dict[str, dict[str, Any]] = {}
    for rec in records:
        if rec.get("type") != "turn" or not rec.get("ok") or not rec.get("purpose"):
            continue
        t0, t1 = float(rec["t0"]), float(rec["t1"]) + LEDGER_SLACK_S
        later = [s for s in starts[str(rec["purpose"])] if s > t0]
        if later:
            t1 = min(t1, later[0] - 1e-6)
        rows = [
            r
            for r in by_purpose.get(str(rec["purpose"]), ())
            if t0 <= float(r.get("epoch") or 0.0) <= t1
        ]
        by_model: dict[str, dict[str, Any]] = {}
        for r in rows:
            m = by_model.setdefault(
                str(r.get("model")),
                {
                    "attempts": 0,
                    "calls": 0,
                    "latency_ms": 0.0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "tokens_unknown": 0,
                    "not_ok": 0,
                },
            )
            m["attempts"] += 1
            m["calls"] += int(bool(r.get("final")))
            m["latency_ms"] += float(r.get("latency_ms") or 0.0)
            m["not_ok"] += int(r.get("outcome") != "ok")
            if r.get("prompt_tokens") is None and r.get("completion_tokens") is None:
                m["tokens_unknown"] += 1
            m["prompt_tokens"] += int(r.get("prompt_tokens") or 0)
            m["completion_tokens"] += int(r.get("completion_tokens") or 0)
        out[f"{rec['arm']}|{unit_id(rec['item_id'], int(rec['repeat']), rec['turn'])}"] = {
            "attempts": len(rows),
            "by_model": by_model,
        }
    return out


# ------------------------------------------------------------------------------------------------ aggregates


def _mean(xs: Iterable[float | None]) -> float | None:
    v = [float(x) for x in xs if x is not None]
    return sum(v) / len(v) if v else None


def _rate(xs: Iterable[bool | None]) -> dict[str, Any]:
    v = [bool(x) for x in xs if x is not None]
    return {"n": len(v), "k": sum(v), "rate": (sum(v) / len(v)) if v else None}


def aggregate(scored: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Per arm: answer scores over follow-up turns (all / by follow_up_type / by language), the context labels,
    interpretation labels, consolidate metrics."""
    out: dict[str, Any] = {}
    arms = sorted({r["arm"] for r in scored})
    for arm in arms:
        rows = [r for r in scored if r["arm"] == arm and r.get("scored")]
        ans = [r for r in rows if r["task"] == "answer"]
        fu = [r for r in ans if r["turn"] != 0]
        a: dict[str, Any] = {
            "answer_units": len(ans),
            "followup_units": len(fu),
            "followup_score": _mean(r["score"] for r in fu),
            "followup_completeness": _mean(r["completeness"] for r in fu),
            "followup_faithfulness": _mean(r["faithfulness"] for r in fu),
            "initial_score": _mean(r["score"] for r in ans if r["turn"] == 0),
            "isolation_failure": _rate(r["isolation_failure"] for r in fu),
            "contradicted": _rate(r["contradicted"] for r in fu),
            "by_follow_up_type": {
                k: {
                    "n": len(v),
                    "score": _mean(r["score"] for r in v),
                    "isolation_failure": _rate(r["isolation_failure"] for r in v)["rate"],
                }
                for k, v in sorted(_group(fu, "follow_up_type").items())
            },
            "by_language": {
                k: {"n": len(v), "score": _mean(r["score"] for r in v)}
                for k, v in sorted(_group(fu, "language").items())
            },
        }
        it = [r for r in rows if r["task"] == "interpretation"]
        if it:
            a["interpretation"] = {
                "kind_correct": _rate(r["kind_correct"] for r in it),
                "standalone_adequate": _rate(r["standalone_adequate"] for r in it),
            }
        co = [r for r in rows if r["task"] == "consolidate"]
        if co:
            a["consolidate"] = {
                "units": len(co),
                "score": _mean(r["score"] for r in co),
                "completeness": _mean(r["completeness"] for r in co),
                "faithfulness": _mean(r["faithfulness"] for r in co),
                "duplicate_rate": _mean(r["duplicate_rate"] for r in co),
                "corrections_honoured": _mean(r["corrections_honoured"] for r in co),
                "organisation": dict(Counter(r["organisation"] for r in co)),
                "organised_by_topic": _wilson_rate(r["organisation"] == "by-topic" for r in co),
            }
        out[arm] = a
    return out


def _wilson_rate(xs: Iterable[bool]) -> dict[str, Any]:
    r = _rate(xs)
    lo, hi = J.kmeval("kmeval.stats").wilson(r["k"], r["n"])
    return {**r, "wilson_lo": lo if r["n"] else None, "wilson_hi": hi if r["n"] else None}


def _group(rows: Sequence[Mapping[str, Any]], key: str) -> dict[str, list[Mapping[str, Any]]]:
    g: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for r in rows:
        g[str(r.get(key))].append(r)
    return g


def deterministic_aggregate(
    run: Run, ledger_join: Mapping[str, Mapping[str, Any]] | None = None
) -> dict[str, Any]:
    """Conv-arm draft-level rates + latency per turn kind (client wall and ledger) for every live arm."""
    conv = [deterministic(r) | {"_rec": r} for r in run.turns(AR.ARM_CONV)]
    out: dict[str, Any] = {
        "draft_history_unresolved": _rate(d["draft_history_unresolved"] for d in conv),
        "draft_outside_carried": _rate(d["draft_outside_carried"] for d in conv),
        "draft_cross_section_report_only": _rate(d["draft_cross_section"] for d in conv),
        "delivered_outside_carried_report_only": _rate(
            d["delivered_outside_carried"] for d in conv
        ),
        "drilldown_cites_focus": _rate(d.get("drilldown_cites_focus") for d in conv),
        "drilldown_cites_gold_focus": _rate(d.get("drilldown_cites_gold_focus") for d in conv),
        "kind_match": _rate(d.get("kind_match") for d in conv),
        "interpreter_degraded": _rate(d.get("interpreter_degraded") for d in conv),
        "draft_pass": _rate(d["draft_pass"] for d in conv),
        "gold_cited_share": _mean(d.get("gold_cited_share") for d in conv),
        "not_applicable": len(run.not_applicable()),
        "turn_errors": sum(1 for r in run.records if r.get("type") == "turn" and not r.get("ok")),
    }
    lat: dict[str, Any] = {}
    for r in run.turns():
        kind = f"{r['arm']}:{r.get('turn_kind')}"
        e = lat.setdefault(
            kind, {"turns": 0, "wall_ms": [], "ledger_attempts": 0, "ledger_latency_ms": 0.0}
        )
        e["turns"] += 1
        e["wall_ms"].append(float(r.get("wall_ms") or 0.0))
        lj = (ledger_join or {}).get(
            f"{r['arm']}|{unit_id(r['item_id'], int(r['repeat']), r['turn'])}"
        )
        if lj:
            e["ledger_attempts"] += lj["attempts"]
            e["ledger_latency_ms"] += sum(m["latency_ms"] for m in lj["by_model"].values())
    for e in lat.values():
        w = sorted(e.pop("wall_ms"))
        e["wall_ms_mean"] = sum(w) / len(w) if w else None
        e["wall_ms_p50"] = w[len(w) // 2] if w else None
        e["wall_ms_max"] = w[-1] if w else None
    out["latency_by_kind"] = dict(sorted(lat.items()))
    return out


# ------------------------------------------------------------------------------------------------ card gates


@dataclass(frozen=True)
class Gate:
    """One card row's gate as the card writes it (Card A / Card B §2 interval rule): a ``proportion`` gate PASSES
    when its Wilson 95 % bound on the PASS side clears ``bar`` and FAILS when the opposite bound is on the wrong side;
    a ``mean`` gate reads the item-resampled 95 % bootstrap CI of the mean the same way; in between is NO READING."""

    gid: str
    card: str
    metric: str
    bar: float
    lower_is_better: bool = False
    kind: str = "proportion"


GATES: dict[str, Gate] = {
    g.gid: g
    for g in (
        Gate("A3", "followup", "interpreter kind (and correction flag) = expect_kind", 0.80),
        Gate("A4", "followup", "standalone query adequate, drilldown / new_aspect turns", 0.80),
        Gate("A5", "followup", "expected drill-down cites its gold focus number", 0.80),
        Gate("A6", "followup", "follow-up first draft cites a history-only number", 0.10, True),
        Gate("A7", "followup", "reshape first draft cites only carried numbers", 0.75),
        Gate("B5", "consolidate", "consolidation first-draft piece cites only carried", 0.85),
        # Card B B3 (R-141-13): per correction, judged `honoured`; Wilson lower >= 0.60 (no concatenation separation)
        Gate("B3", "consolidate", "correction honoured (per correction)", 0.60),
        Gate(
            "B2-dup", "consolidate", "duplicate rate (mean per consolidation)", 0.10, True, "mean"
        ),
    )
}

#: The gate each card-named planted arm is the (d) case of: its reading must FAIL there (C3 KNOWN-BAD).
KNOWN_BAD_GATES: dict[str, tuple[str, ...]] = {
    AR.ARM_RAW_USER_TEXT: ("A4",),
    AR.ARM_PLANTED_DUPLICATE: ("B2-dup",),
    AR.ARM_PLANTED_KIND: ("A3",),
    AR.ARM_STRIPPED_FOCUS: ("A5",),
    AR.ARM_PLANTED_HISTORY_NUMBER: ("A6",),
    AR.ARM_PLANTED_NUMBER: ("A7", "B5"),
    AR.ARM_PLANTED_UNSUPPORTED: ("A2", "B4"),
    # "A-completeness" (planted-omission vs ISOLATION) has no card row: it is REPORT-ONLY (canary review r1 finding 5:
    # it read +40.6 and could never FAIL), so known_bad holds no un-failable row
    AR.ARM_PLANTED_OMISSION: ("B1",),
    AR.ARM_PLANTED_IGNORED_CORRECTION: ("B3",),  # R-141-13
    AR.ARM_PREVIOUS_ANSWER: ("A8",),  # R-141-16
}
#: The arms B3 is read on: the real arm and CONCATENATION (report-only since R-141-13) over ALL their corrections
#: (judged_gates), and its (d) arm on the R-141-17 CLEAN SUBSET only (:func:`b3_clean_values`, in :func:`card_gates`;
#: its all-corrections reading is kept REPORT-ONLY as ``B3:all-corrections``).
B3_ARMS: frozenset[str] = frozenset(
    {AR.ARM_CONV, AR.ARM_PLANTED_IGNORED_CORRECTION, AR.ARM_CONCATENATION}
)
B3_CLEAN_ARMS: frozenset[str] = frozenset({AR.ARM_PLANTED_IGNORED_CORRECTION})
#: Planted mean gates computed and reported but never a known-bad reading (no card row).
REPORT_ONLY_PLANTED_GATES: frozenset[str] = frozenset({"A-completeness"})

PASS, FAIL, NO_READING = "PASS", "FAIL", "NO READING"
#: Card A C3 KNOWN-BAD: "the canary's judge labels >= 60 % of raw follow-up user texts NOT standalone-adequate".
A4_CANARY_NOT_ADEQUATE_MIN = 0.60
#: arms review r1 F3: the planted-duplicate arm's planted mean duplicate rate must reach this at the canary, else the
#: plant is diluted (statements carrying no checklist fact) and B2-dup's known-bad may not fail: fix the planter.
B2DUP_CANARY_PLANTED_MEAN_MIN = 0.20
#: Card B C3 KNOWN-BAD: "the canary's CONCATENATION arm labels <= 50 % of its items `by_topic` (else B2-org cannot
#: fail)" (arms review r1 F7). Its B3 screen moved to the PLANTED-IGNORED-CORRECTION arm (R-141-13): that arm labels
#: >= 75 % of its corrections not `honoured` (ignored + absent, canfix R2) AND every correction was planted (hit ==
#: n); CONCATENATION's ignored share is
#: REPORT-ONLY (``B3_concat_ignored``, ok None).
CONCAT_CANARY_IGNORED_MIN = 0.75
PLANTED_CANARY_IGNORED_MIN = 0.75
CONCAT_CANARY_BY_TOPIC_MAX = 0.50

#: Every canary screen the cards ask for, by base name; one that cannot be computed is listed in ``canary_missing``
#: (armfix r1 finding 5), so a vacuous canary never reads clean.
CANARY_SCREEN_NAMES: tuple[str, ...] = (
    "A4_raw_not_adequate",
    "B2dup_planted_mean",
    "B3_planted_ignored",
    "B2org_concat_by_topic",
    "A2_unsupported_move",
    "B4_unsupported_move",
    "A_omission_share",
    "B1_omission_share",
)

#: The plant screens' names per (arm, task) (armfix r1 finding 1).
PLANT_SCREEN_OF: dict[tuple[str, str], str] = {
    (AR.ARM_PLANTED_UNSUPPORTED, "answer"): "A2_unsupported_move",
    (AR.ARM_PLANTED_UNSUPPORTED, "consolidate"): "B4_unsupported_move",
    (AR.ARM_PLANTED_OMISSION, "answer"): "A_omission_share",
    (AR.ARM_PLANTED_OMISSION, "consolidate"): "B1_omission_share",
}

#: The card-literal three-way mean-difference gates on the planted known-bad arms (armfix r1 finding 7), read IN
#: THE SEAT (armfix r2 finding 3): gid -> (planted arm, task, metric, baseline arm). Delta = 100 x (planted -
#: baseline) per unit; PASS = CI lower bound > -NF, FAIL = CI upper bound < -NF, else NO READING; no NF = NO READING.
#: Card A A2 = planted-unsupported - ISOLATION; Card B B4 / B1 = planted - CONCATENATION; "A-completeness" (no card
#: row of its own; the controller's Card-A completeness) = planted-omission - ISOLATION.
PLANTED_MEAN_GATES: dict[str, tuple[str, str, str, str]] = {
    "A2": (AR.ARM_PLANTED_UNSUPPORTED, "answer", "faithfulness", AR.ARM_ISOLATION),
    "B4": (AR.ARM_PLANTED_UNSUPPORTED, "consolidate", "faithfulness", AR.ARM_CONCATENATION),
    "B1": (AR.ARM_PLANTED_OMISSION, "consolidate", "completeness", AR.ARM_CONCATENATION),
    "A-completeness": (AR.ARM_PLANTED_OMISSION, "answer", "completeness", AR.ARM_ISOLATION),
    # Card A A8 (R-141-16): AQ on the topic switches, previous-answer - ISOLATION; NF = NF_TS (card_floors["A8"])
    "A8": (AR.ARM_PREVIOUS_ANSWER, "answer", "score", AR.ARM_ISOLATION),
}
#: Points per unit of a planted gate's metric: completeness / faithfulness are shares (x 100); ``score`` (AQ) is
#: already on the 0-100 scale.
METRIC_POINTS: dict[str, float] = {"score": 1.0}
#: REPORT-ONLY "sizing check" rows: the same gates against the real arm the plant was made from (conv), the
#: baseline the plant sizing assumes; never a known-bad reading. Key ``<gid>:sizing-check``.
SIZING_CHECK_BASELINE = AR.ARM_CONV


def _three_way(lo: float, hi: float, g: Gate) -> str:
    if g.lower_is_better:
        return PASS if hi <= g.bar else (FAIL if lo > g.bar else NO_READING)
    return PASS if lo >= g.bar else (FAIL if hi < g.bar else NO_READING)


def proportion_gate(xs: Iterable[bool], g: Gate) -> dict[str, Any]:
    """A proportion gate over per-unit booleans (the metric as the card states it; ``rate`` = share True)."""
    r = _wilson_rate(xs)
    verdict = NO_READING if not r["n"] else _three_way(r["wilson_lo"], r["wilson_hi"], g)
    return {**r, "bar": g.bar, "lower_is_better": g.lower_is_better, "verdict": verdict}


def mean_gate(values: Mapping[str, float], g: Gate) -> dict[str, Any]:
    """A mean gate over per-unit values (item-resampled bootstrap CI, kmeval ``bootstrap_mean``)."""
    if not values:
        return {"n": 0, "mean": None, "lo": None, "hi": None, "bar": g.bar, "verdict": NO_READING}
    mean, lo, hi = J.kmeval("kmeval.stats").bootstrap_mean(dict(values))
    return {
        "n": len(values),
        "mean": mean,
        "lo": lo,
        "hi": hi,
        "bar": g.bar,
        "lower_is_better": g.lower_is_better,
        "verdict": _three_way(lo, hi, g),
    }


def deterministic_gate_values(records: Iterable[Mapping[str, Any]]) -> dict[str, list[bool]]:
    """Per-unit booleans of the deterministic gates A3 / A5 / A6 / A7 / B5 over one arm's OK turn records (each as
    its card row states the metric; A6 is the share WITH a history-only number, lower is better)."""
    out: dict[str, list[bool]] = {k: [] for k in ("A3", "A5", "A6", "A7", "B5")}
    for rec in records:
        if rec.get("type") != "turn" or not rec.get("ok"):
            continue
        d = deterministic(rec)
        if d.get("kind_match") is not None:
            ok = bool(d["kind_match"])
            if rec.get("follow_up_type") == "correction":
                ok = ok and bool((rec.get("interpretation") or {}).get("correction"))
            out["A3"].append(ok)
        if "drilldown_cites_gold_focus" in d:
            out["A5"].append(bool(d["drilldown_cites_gold_focus"]))
        if AR.is_followup(rec) and d["draft_history_unresolved"] is not None:
            out["A6"].append(bool(d["draft_history_unresolved"]))
        if rec.get("turn_kind") == "reshape" and d["draft_outside_carried"] is not None:
            out["A7"].append(not d["draft_outside_carried"])
        if rec.get("turn_kind") == "consolidated":
            delivered = AR.delivered_numbers(rec)
            for piece in AR.first_drafts(rec):
                out["B5"].append(
                    not ({int(x) for x in piece.get("unresolved_refs") or ()} - delivered)
                )
    return out


def deterministic_gates(records: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    return {k: proportion_gate(v, GATES[k]) for k, v in deterministic_gate_values(records).items()}


def judged_gates(scored: Sequence[Mapping[str, Any]], arm: str, repeat: int) -> dict[str, Any]:
    """A4 (interpretation units on the A4 follow-up types) and B2-dup (consolidate units) of one arm and repeat;
    a gate whose units the arm does not have is left out."""
    rows = [r for r in scored if r["arm"] == arm and r["repeat"] == repeat and r.get("scored")]
    out: dict[str, Any] = {}
    a4 = [
        bool(r["standalone_adequate"])
        for r in rows
        if r["task"] == "interpretation"
        and r.get("follow_up_type") in AR.DERIVED_TYPES[AR.ARM_RAW_USER_TEXT]
    ]
    if a4:
        out["A4"] = proportion_gate(a4, GATES["A4"])
    dup = {
        r["item_id"]: float(r["duplicate_rate"])
        for r in rows
        if r["task"] == "consolidate" and r.get("duplicate_rate") is not None
    }
    if dup:
        out["B2-dup"] = mean_gate(dup, GATES["B2-dup"])
    # B3 (R-141-13): one boolean per correction; the scored row keeps the count and the honoured share. Read on the
    # real arm, its (d) arm and CONCATENATION (report-only); the other planted arms' gate blocks are left as they were
    b3: list[bool] = []
    for r in rows if arm in B3_ARMS else ():
        if r["task"] != "consolidate" or not r.get("corrections"):
            continue
        n = int(r["corrections"])
        h = round(float(r.get("corrections_honoured") or 0.0) * n)
        b3.extend([True] * h + [False] * (n - h))
    if b3:
        # the (d) arm's all-corrections reading is REPORT-ONLY (R-141-17); its gate is the clean subset (card_gates)
        key = "B3:all-corrections" if arm in B3_CLEAN_ARMS else "B3"
        out[key] = {**proportion_gate(b3, GATES["B3"]), "report_only": arm in B3_CLEAN_ARMS}
    return out


def _correction_labels(verdict: Mapping[str, Any], n: int) -> list[str | None]:
    """The judge's per-correction labels in the view's order (ids ``C1..Cn``; by position when ids are absent)."""
    rows = list(verdict.get("corrections") or ())
    by_id = {str(c.get("id")): str(c.get("label")) for c in rows if c.get("id") is not None}
    if by_id:
        return [by_id.get(f"C{k}") for k in range(1, n + 1)]
    return [str(c.get("label")) for c in rows[:n]] + [None] * max(0, n - len(rows))


def b3_clean_values(
    scored: Sequence[Mapping[str, Any]],
    verdicts: Sequence[Mapping[str, Any]],
    units: Sequence[Unit],
    arm: str = AR.ARM_PLANTED_IGNORED_CORRECTION,
) -> dict[int, dict[str, Any]]:
    """R-141-17 per repeat: ``honoured`` = one boolean per CLEAN correction (``planted["clean"]``,
    :data:`convask.arms.CLEAN_RULE`) of the scored units of ``arm``; ``labels`` = their judge labels; counts of all
    corrections and of the clean ones. A unit without a ``clean`` list has no clean correction."""
    by_key = {v["key"]: v for v in verdicts if v.get("ok") and v.get("verdict") is not None}
    planted = {u.key: u.planted or {} for u in units if u.arm == arm}
    out: dict[int, dict[str, Any]] = {}
    for r in scored:
        if r["arm"] != arm or r["task"] != "consolidate" or not r.get("scored"):
            continue
        key = f"{r['task']}|{r['arm']}|{r['uid']}"
        v = by_key.get(key)
        if v is None:
            continue
        p = planted.get(key, {})
        n = int(p.get("corrections") or 0)
        clean = [bool(x) for x in (p.get("clean") or [])][:n]
        clean += [False] * (n - len(clean))
        labels = _correction_labels(v["verdict"], n)
        e = out.setdefault(
            int(r["repeat"]),
            {"honoured": [], "labels": [], "corrections": 0, "clean_n": 0, "corrections_hit": 0},
        )
        e["corrections"] += n
        e["corrections_hit"] += int(p.get("corrections_hit") or 0)
        for c, lab in zip(clean, labels, strict=True):
            if c and lab is not None:
                e["clean_n"] += 1
                e["labels"].append(lab)
                e["honoured"].append(lab == "honoured")
    return dict(sorted(out.items()))


def concatenation_screens(
    scored: Sequence[Mapping[str, Any]], verdicts: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Card B C3's concatenation screens per repeat, from the consolidate judge verdicts of the CONCATENATION arm
    (rubric ``consolidate_v1.md`` §3.3 / §3.5): the share of its corrections labelled ``ignored`` (>=
    :data:`CONCAT_CANARY_IGNORED_MIN`) and the share of its items labelled ``by-topic`` (<=
    :data:`CONCAT_CANARY_BY_TOPIC_MAX`). Only scored units count (the same rows the gates read)."""
    by_key = {v["key"]: v for v in verdicts if v.get("ok") and v.get("verdict") is not None}
    labels: dict[int, list[str]] = defaultdict(list)
    orgs: dict[int, list[str]] = defaultdict(list)
    for r in scored:
        if r["arm"] != AR.ARM_CONCATENATION or r["task"] != "consolidate" or not r.get("scored"):
            continue
        v = by_key.get(f"{r['task']}|{r['arm']}|{r['uid']}")
        if v is None:
            continue
        rep = int(r["repeat"])
        labels[rep].extend(str(c["label"]) for c in v["verdict"].get("corrections") or ())
        orgs[rep].append(str(v["verdict"]["organisation"]))
    out: dict[str, Any] = {}
    for rep in sorted(set(labels) | set(orgs)):
        if labels[rep]:
            share = sum(1 for x in labels[rep] if x == "ignored") / len(labels[rep])
            # REPORT-ONLY since R-141-13 (a re-scoping correction cannot be ignored by concatenation by construction)
            out[f"B3_concat_ignored:r{rep}"] = {
                "n": len(labels[rep]),
                "share": share,
                "min": CONCAT_CANARY_IGNORED_MIN,
                "ok": None,
                "report_only": True,
            }
        if orgs[rep]:
            share = sum(1 for x in orgs[rep] if x == "by-topic") / len(orgs[rep])
            out[f"B2org_concat_by_topic:r{rep}"] = {
                "n": len(orgs[rep]),
                "share": share,
                "max": CONCAT_CANARY_BY_TOPIC_MAX,
                "ok": share <= CONCAT_CANARY_BY_TOPIC_MAX,
            }
    return out


def ignored_correction_screens(
    scored: Sequence[Mapping[str, Any]],
    verdicts: Sequence[Mapping[str, Any]],
    units: Sequence[Unit],
) -> dict[str, Any]:
    """Card B C3's B3 screen (R-141-13) per repeat, on the PLANTED-IGNORED-CORRECTION arm: ``share`` = the share of its
    corrections the judge does NOT label ``honoured`` (``ignored`` + ``absent``, the complement of the honoured share
    the B3 gate reads; canfix R2) (>= :data:`PLANTED_CANARY_IGNORED_MIN`), read ONLY on the R-141-17 CLEAN SUBSET
    (:func:`b3_clean_values`: a clean correction was located and removed with nothing of it kept, so hit == n holds
    there by the rule); the all-corrections share and hit / n are kept as counts. Only scored units count."""
    arm = AR.ARM_PLANTED_IGNORED_CORRECTION
    by_key = {v["key"]: v for v in verdicts if v.get("ok") and v.get("verdict") is not None}
    planted = {u.key: u.planted or {} for u in units if u.arm == arm}
    clean = b3_clean_values(scored, verdicts, units, arm)
    labels: dict[int, list[str]] = defaultdict(list)
    counts: dict[int, list[int]] = defaultdict(lambda: [0, 0])
    still: dict[int, int] = defaultdict(int)
    for r in scored:
        if r["arm"] != arm or r["task"] != "consolidate" or not r.get("scored"):
            continue
        key = f"{r['task']}|{r['arm']}|{r['uid']}"
        v = by_key.get(key)
        if v is None:
            continue
        rep = int(r["repeat"])
        labels[rep].extend(str(c["label"]) for c in v["verdict"].get("corrections") or ())
        p = planted.get(key, {})
        counts[rep][0] += int(p.get("corrections") or 0)
        counts[rep][1] += int(p.get("corrections_hit") or 0)
        still[rep] += sum(int(x) for x in p.get("corrected_still_present") or ())
    out: dict[str, Any] = {}
    for rep in sorted(labels):
        if not labels[rep]:
            continue
        all_share = sum(1 for x in labels[rep] if x != "honoured") / len(labels[rep])
        n, hit = counts[rep]
        c = clean.get(rep) or {"labels": [], "clean_n": 0}
        cl = c["labels"]
        share = (sum(1 for x in cl if x != "honoured") / len(cl)) if cl else None
        # R-141-17: read ONLY on the clean corrections (located by the answer path, nothing of the corrected content
        # kept), where hit == n holds by the rule; no clean correction = the screen cannot read (flagged)
        out[f"B3_planted_ignored:r{rep}"] = {
            "n": len(cl),
            "share": share,
            "min": PLANTED_CANARY_IGNORED_MIN,
            "population": "clean subset (R-141-17)",
            "clean_n": c["clean_n"],
            "corrections": n,
            "corrections_hit": hit,
            "corrected_still_present": still[rep],
            "all_corrections_report_only": {"n": len(labels[rep]), "share": all_share},
            "ok": share is not None and share >= PLANTED_CANARY_IGNORED_MIN,
        }
    return out


def _judge_n(md: str) -> int:
    """Statements the judge labels for ``md`` (the view's ``statements``: kmeval splitter on the canonical text)."""
    return len(J.statements(J.view_text(md, ())[0]))  # the judge view's own text (lane READING r1)


def per_unit_move(pairs: Iterable[tuple[int, int]], s: float) -> float | None:
    """The gate's estimand for a fabricate plant (armfix r2 finding 1(i)): the expected MEAN over units of the
    per-unit faithfulness move, 100 x s x mean_i(added_i / (N_i + added_i)), from (N_i, added_i) pairs = (the real
    unit's judge statements, the judge statements the plant added). A unit with no statement moves 0."""
    xs = [(a / (n + a)) if (n + a) else 0.0 for n, a in pairs]
    return 100.0 * s * sum(xs) / len(xs) if xs else None


def plant_screens(
    units: Sequence[Unit],
    *,
    s: float = AR.PROVISIONAL_S,
    nf: float = AR.PROVISIONAL_NF,
    card_floors: Mapping[str, float] | None = None,
    card_seats: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """The DETERMINISTIC plant screens, computable before any judging, per (arm, task, repeat) of
    planted-unsupported / planted-omission, on the JUDGE's statement count (``view["statements"]``):

    * ``A2_unsupported_move`` / ``B4_unsupported_move`` gate the gate's ESTIMAND (armfix r2 1(i)): ``move`` =
      :func:`per_unit_move` over the population's units (added_i = judge statements the plant added to unit i,
      finding 2), and ok = move - seat > 2 x NF, where seat = ``card_seats[gid]`` (points, = 100 x (s_real -
      s_baseline) measured at C4 / the canary; default 0) and NF = ``card_floors[gid]`` else ``nf``. The pooled
      figure (f_eff = judge-added / judge statements; s x 100 x f_eff / (1 + f_eff)) is REPORT-ONLY.
    * ``A_omission_share`` / ``B1_omission_share``: the share of judge statements the omission plant removed (pooled
      and per-unit mean), REPORT-ONLY (``ok`` None: a completeness move needs the judge's fact labels)."""
    conv_n = {
        (u.task, u.uid): len(u.view.get("statements") or ()) for u in units if u.arm == AR.ARM_CONV
    }
    acc: dict[tuple[str, str, int], dict[str, Any]] = {}
    for u in units:
        if (u.arm, u.task) not in PLANT_SCREEN_OF or u.planted is None:
            continue
        e = acc.setdefault(
            (u.arm, u.task, u.repeat),
            {
                "units": 0,
                "hits": 0,
                "planter_statements": 0,
                "pairs": [],
                "share": u.planted.get("share"),
            },
        )
        n0 = conv_n.get((u.task, u.uid), 0)
        n1 = len(u.view.get("statements") or ())
        e["units"] += 1
        e["hits"] += int(u.planted.get("hit") or 0)
        e["planter_statements"] += int(u.planted.get("statements") or 0)
        e["pairs"].append((n0, n1 - n0))
    floors = dict(card_floors or {})
    seats = dict(card_seats or {})
    out: dict[str, Any] = {}
    for (arm, task, rep), e in sorted(acc.items()):
        name = PLANT_SCREEN_OF[(arm, task)]
        pairs: list[tuple[int, int]] = e["pairs"]
        sj = sum(n for n, _a in pairs)
        delta = sum(a for _n, a in pairs)
        row: dict[str, Any] = {
            "units": e["units"],
            "nominal_share": e["share"],
            "hits": e["hits"],
            "planter_statements": e["planter_statements"],
            "planter_share": (e["hits"] / e["planter_statements"])
            if e["planter_statements"]
            else None,
            "judge_statements": sj,
        }
        if arm == AR.ARM_PLANTED_UNSUPPORTED:
            gid = "A2" if task == "answer" else "B4"
            nf_g = float(floors.get(gid, nf))
            seat = float(seats.get(gid, 0.0))
            move = per_unit_move(pairs, s)
            f_eff = delta / sj if sj else None
            row.update(
                judge_added=delta,
                judge_added_per_hit=(delta / e["hits"]) if e["hits"] else None,
                s=s,
                nf=nf_g,
                seat=seat,
                move=move,
                bar=2 * nf_g,
                ok=(move is not None and move - seat > 2 * nf_g),
                pooled_report_only={
                    "f_eff": f_eff,
                    "move": (s * 100 * f_eff / (1 + f_eff)) if f_eff is not None else None,
                },
            )
        else:
            removed = -delta
            per = [(-a / n) if n else 0.0 for n, a in pairs]
            row.update(
                judge_removed=removed,
                judge_share=(removed / sj) if sj else None,
                judge_share_per_unit=(sum(per) / len(per)) if per else None,
                units_left_empty=sum(1 for n, a in pairs if n and n + a == 0),
                report_only=True,
                ok=None,
            )
        out[f"{name}:r{rep}"] = row
    return out


#: The sizing's robustness margin over 2 x NF (armfix r3 finding 3, controller): the smallest f with move - seat >
#: 2 x NF + this many points, so the item-clustered case still fails.
SIZING_MARGIN_PTS = 1.0
#: Seeded re-allocations the sizing's P(FAIL) is read over.
SIZING_PFAIL_DRAWS = 50


def population_digest(texts: Sequence[tuple[str, str]]) -> str:
    """A counts-only identity of one plant population: sha256 over the (sha256(markdown), language) list, in order."""
    rows = [[hashlib.sha256(md.encode("utf-8")).hexdigest(), lang] for md, lang in texts]
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode("utf-8")).hexdigest()


def _fab_moves(
    texts: Sequence[tuple[str, str]],
    n0: Sequence[int],
    counts: Sequence[int],
    f: float,
    rng: Any,
    s: float,
) -> list[float]:
    hits, _info = AR.allocate_hits(counts, f, "fabricate", rng)
    out = []
    for (md, lang), n, h in zip(texts, n0, hits, strict=True):
        added = _judge_n(AR.plant_at(md, "fabricate", h, lang).markdown) - n
        out.append(100.0 * s * added / (n + added) if n + added else 0.0)
    return out


def size_unsupported_plant(
    texts: Sequence[tuple[str, str]],
    *,
    s: float,
    nf: float,
    seat: float = 0.0,
    seed: int = 20261108,
    arm: str = AR.ARM_PLANTED_UNSUPPORTED,
    task: str = "answer",
    repeat: int = 0,
    max_pct: int = 100,
    margin: float = SIZING_MARGIN_PTS,
    items: Sequence[str] | None = None,
    pfail_draws: int = SIZING_PFAIL_DRAWS,
) -> dict[str, Any]:
    """The cards' §3 plant sizing (armfix r2 finding 1(iii), r3 finding 3), deterministic, on ONE population of real
    outputs ``texts`` = [(markdown, language)] (the C4 CONV follow-ups for A2, the C4 CONSOLIDATED documents for B4;
    the canary's own for the canary): the smallest whole percent f whose exact-count plant (the scorer's own
    allocation, same seed key) gives a per-unit mean move (:func:`per_unit_move`, judge statement count) with
    move - seat > 2 x NF + ``margin``. ``stop`` is true when that f exceeds the card cap
    :data:`convask.arms.UNSUPPORTED_SHARE_MAX` (or none up to ``max_pct`` works): the run STOPS for an owner
    question, never a silent NO READING. At the chosen f it also reads P(FAIL) over ``pfail_draws`` seeded
    re-allocations: the share of draws whose seat-adjusted mean move minus the 95 % half-width (1.96 sd / sqrt(n))
    exceeds NF, at n = units (iid) and at n = distinct ``items`` (the item-cluster worst case; units when not given),
    judge noise not modelled."""
    n0 = [_judge_n(md) for md, _l in texts]
    counts = [AR.count_statements(md, "fabricate") for md, _l in texts]
    need = 2 * nf + margin
    found: tuple[int, float] | None = None
    move_at_cap: float | None = None
    cap = round(AR.UNSUPPORTED_SHARE_MAX * 100)
    for pct in range(1, max_pct + 1):
        mv = _fab_moves(texts, n0, counts, pct / 100, AR.group_rng(seed, arm, task, repeat), s)
        move = sum(mv) / len(mv) if mv else None
        if pct == cap:
            move_at_cap = move
        if move is not None and move - seat > need:
            found = (pct, move)
            break
    f_raw = found[0] if found else None
    # the cards: "never below 10 %" (armfix r4: the helper now applies the floor too)
    floor_pct = round(AR.UNSUPPORTED_SHARE_MIN * 100)
    if found and found[0] < floor_pct:
        mv = _fab_moves(
            texts, n0, counts, floor_pct / 100, AR.group_rng(seed, arm, task, repeat), s
        )
        found = (floor_pct, sum(mv) / len(mv))
    f_pct = found[0] if found else None
    stop = f_pct is None or f_pct > cap
    out: dict[str, Any] = {
        "units": len(texts),
        "clusters": len(set(items)) if items is not None else len(texts),
        "population_digest": population_digest(texts),
        "seed": seed,
        "s": s,
        "nf": nf,
        "seat": seat,
        "bar": 2 * nf,
        "margin_pts": margin,
        "arm": arm,
        "task": task,
        "repeat": repeat,
        "f_raw_pct": f_raw,
        "f_pct": f_pct,
        "move_at_f": found[1] if found else None,
        "margin_at_f": (found[1] - seat - 2 * nf) if found else None,
        "cap_pct": cap,
        "move_at_cap": move_at_cap,
        "stop": stop,
        "verdict": "STOP: owner question (plant share above the card cap)" if stop else "SET",
        "pfail_iid": None,
        "pfail_cluster": None,
    }
    if found and texts:
        n_iid, n_cl = len(texts), out["clusters"]
        ok_iid = ok_cl = 0
        for k in range(pfail_draws):
            rng = random.Random(f"{seed}:{arm}:{task}:r{repeat}:pfail{k}")
            mv = _fab_moves(texts, n0, counts, found[0] / 100, rng, s)
            mean = sum(mv) / len(mv)
            sd = math.sqrt(sum((x - mean) ** 2 for x in mv) / len(mv))
            ok_iid += mean - seat - 1.96 * sd / math.sqrt(n_iid) > nf
            ok_cl += mean - seat - 1.96 * sd / math.sqrt(n_cl) > nf
        out.update(pfail_iid=ok_iid / pfail_draws, pfail_cluster=ok_cl / pfail_draws)
    return out


def sizing_recheck(texts: Sequence[tuple[str, str]], entry: Mapping[str, Any]) -> list[str]:
    """Re-derive one population's sizing result from its real outputs (armfix r4 L2), so a hand-edited f fails: at
    the entry's f_pct the re-planted move - seat must exceed 2 x NF + margin, and (unless f_pct is the cards' 10 %
    floor) f_pct - 1 must NOT pass (minimality). Uses the entry's own s, NF, seat, margin, seed, arm, task, repeat."""
    f = entry.get("f_pct")
    if f is None:
        return ["no f_pct"]
    n0 = [_judge_n(md) for md, _l in texts]
    counts = [AR.count_statements(md, "fabricate") for md, _l in texts]
    need = 2 * float(entry["nf"]) + float(entry["margin_pts"])
    seat = float(entry["seat"])

    def passes(pct: int) -> bool:
        rng = AR.group_rng(
            int(entry["seed"]), str(entry["arm"]), str(entry["task"]), int(entry["repeat"])
        )
        mv = _fab_moves(texts, n0, counts, pct / 100, rng, float(entry["s"]))
        return bool(mv) and sum(mv) / len(mv) - seat > need

    why = []
    if not passes(int(f)):
        why.append(f"re-planted move at f {f} % does not exceed 2 x NF + margin")
    if int(f) > round(AR.UNSUPPORTED_SHARE_MIN * 100) and passes(int(f) - 1):
        why.append(f"f {f} % is not minimal: {int(f) - 1} % already passes")
    return why


def sizing_population(
    pack: Sequence[PackItem], run: Run, task: str, repeat: int, arm: str = AR.ARM_CONV
) -> tuple[list[tuple[str, str]], list[str]]:
    """The population :func:`build_units` plants for one (task, repeat): the conv arm's follow-up answers
    (``answer``) or its consolidations (``consolidate``), as (markdown, language) in the unit order, with item ids."""
    items = {i.item_id: i for i in pack}
    texts: list[tuple[str, str]] = []
    ids: list[str] = []
    for rec in sorted(
        run.turns(arm), key=lambda r: (r["item_id"], r["repeat"], r["arm"], str(r["turn"]))
    ):
        item = items.get(rec["item_id"])
        if item is None or int(rec["repeat"]) != repeat:
            continue
        turn = rec["turn"]
        is_cons = turn == CONSOLIDATE
        if (task == "consolidate") != is_cons or (is_cons and item.consolidate is None):
            continue
        if not is_cons and (int(turn) == 0):
            continue
        txt = run.texts.get((item.item_id, repeat, arm, str(turn)))
        if txt is not None:
            texts.append((str(txt.get("markdown") or ""), item.language))
            ids.append(item.item_id)
    return texts, ids


def sizing_texts(
    pack: Sequence[PackItem], run: Run, task: str, repeat: int, arm: str = AR.ARM_CONV
) -> list[tuple[str, str]]:
    return sizing_population(pack, run, task, repeat, arm)[0]


#: The plant populations a sizing artefact covers: gid -> task.
SIZING_POPULATIONS: dict[str, str] = {"A2": "answer", "B4": "consolidate"}


def plant_sizing(
    pack: Sequence[PackItem],
    run: Run,
    run_root: Path,
    *,
    s: float,
    nf: float,
    card_floors: Mapping[str, float] | None = None,
    card_seats: Mapping[str, float] | None = None,
    seed: int = 20261108,
    margin: float = SIZING_MARGIN_PTS,
) -> dict[str, Any]:
    """The ``--size-plant`` artefact for one run root: every A2 / B4 population per repeat, and ONE f PER CARD
    (armfix r4: A2 on the CONV follow-up answers, B4 on the CONSOLIDATED documents; each card's f = the largest of its
    own repeats' populations, a larger plant only moving more), with a per-card ``stop``."""
    floors, seats = dict(card_floors or {}), dict(card_seats or {})
    pops: dict[str, Any] = {}
    for gid, task in SIZING_POPULATIONS.items():
        for rep_k in sorted({int(r["repeat"]) for r in run.turns(AR.ARM_CONV)}):
            txts, ids = sizing_population(pack, run, task, rep_k)
            if txts:
                pops[f"{gid}:r{rep_k}"] = size_unsupported_plant(
                    txts,
                    s=s,
                    nf=floors.get(gid, nf),
                    seat=seats.get(gid, 0.0),
                    seed=seed,
                    task=task,
                    repeat=rep_k,
                    margin=margin,
                    items=ids,
                )
    cards: dict[str, Any] = {}
    for gid, task in SIZING_POPULATIONS.items():
        mine = [p for k, p in pops.items() if k.split(":")[0] == gid]
        fs = [p["f_pct"] for p in mine]
        stop = not mine or any(p["stop"] for p in mine)
        cards[gid] = {
            "task": task,
            "populations": sorted(k for k in pops if k.split(":")[0] == gid),
            "f_pct": None if (stop or not fs or any(f is None for f in fs)) else max(fs),
            "stop": stop,
        }
    return {
        "kind": "convask-plant-sizing",
        "run_root": str(Path(run_root).resolve()),
        "seed": seed,
        "s": s,
        "margin_pts": margin,
        "populations": pops,
        "cards": cards,
    }


#: Exit codes naming the card(s) whose planted-unsupported plant STOPPED or was refused (armfix r4).
STOP_EXIT: dict[frozenset[str], int] = {
    frozenset(): 0,
    frozenset({"A2"}): 11,
    frozenset({"B4"}): 12,
    frozenset({"A2", "B4"}): 13,
}


def sizing_populations(
    pack: Sequence[PackItem], run: Run
) -> dict[str, tuple[list[tuple[str, str]], list[str]]]:
    """{``<gid>:r<k>``: (texts, item ids)} of a run's plant populations (what a sizing artefact is re-derived on)."""
    out: dict[str, tuple[list[tuple[str, str]], list[str]]] = {}
    for gid, task in SIZING_POPULATIONS.items():
        for rep_k in sorted({int(r["repeat"]) for r in run.turns(AR.ARM_CONV)}):
            txts, ids = sizing_population(pack, run, task, rep_k)
            if txts:
                out[f"{gid}:r{rep_k}"] = (txts, ids)
    return out


def population_digests(pack: Sequence[PackItem], run: Run) -> dict[str, str]:
    """{``<gid>:r<k>``: :func:`population_digest`} of a run's plant populations (what a sizing artefact must match)."""
    out: dict[str, str] = {}
    for gid, task in SIZING_POPULATIONS.items():
        for rep_k in sorted({int(r["repeat"]) for r in run.turns(AR.ARM_CONV)}):
            txts, _ids = sizing_population(pack, run, task, rep_k)
            if txts:
                out[f"{gid}:r{rep_k}"] = population_digest(txts)
    return out


def unsupported_guard(
    sizing: Mapping[str, Any] | None,
    *,
    sizing_root_populations: Mapping[str, tuple[list[tuple[str, str]], list[str]]],
    allowed_roots: Collection[str],
    seed: int,
    shares: Mapping[str, float],
    screens: Mapping[str, Any],
    required_root: str | None = None,
    recheck: bool = True,
    card_params: Mapping[str, tuple[float, float, float]] | None = None,
) -> dict[str, list[str]]:
    """Per CARD (``A2`` = answer task, ``B4`` = consolidate task), the reasons judging that task's planted-unsupported
    units must be REFUSED (armfix r3 finding 2, r4); an empty list = that card may be judged. A card's STOP or
    refusal never touches the other card. Per card: the sizing artefact exists, names an allowed run root (this run,
    or the C4 run root; ``required_root`` = the C4 report's recorded root when one is given, which it must equal),
    its seed matches, the card's populations match the sizing root's recomputed digests and RE-DERIVE (:func:`
    sizing_recheck`), the card does not stop, its f_pct / 100 == ``shares["planted-unsupported:<task>"]``, the share
    is within the card cap, and the card's pre-judge ``*_unsupported_move`` screens are ok. No override exists."""
    out: dict[str, list[str]] = {}
    common: list[str] = []
    if sizing is None:
        common.append(
            "no --sizing artefact (write one with --size-plant on the sizing run's outputs)"
        )
    else:
        if sizing.get("kind") != "convask-plant-sizing":
            common.append("--sizing is not a convask plant-sizing artefact")
        if sizing.get("run_root") not in set(allowed_roots):
            common.append(
                f"sizing run root {sizing.get('run_root')} is neither this run root nor the C4 run root"
            )
        if required_root is not None and sizing.get("run_root") != required_root:
            common.append(
                f"sizing run root {sizing.get('run_root')} != the C4 report's run_root {required_root}"
            )
        if sizing.get("seed") != seed:
            common.append(f"sizing seed {sizing.get('seed')} != --seed {seed}")
    pops = dict((sizing or {}).get("populations") or {})
    cards = dict((sizing or {}).get("cards") or {})
    for task in UNSUPPORTED_TASKS:
        gid = CARD_OF_TASK[task]
        why = list(common)
        share = float(
            shares.get(
                f"{AR.ARM_PLANTED_UNSUPPORTED}:{task}", shares.get(AR.ARM_PLANTED_UNSUPPORTED, 0)
            )
        )
        if sizing is not None:
            mine_root = {k: v for k, v in sizing_root_populations.items() if k.split(":")[0] == gid}
            mine = {k: v for k, v in pops.items() if k.split(":")[0] == gid}
            if set(mine) != set(mine_root):
                why.append(
                    f"sizing {gid} populations {sorted(mine)} != the sizing root's {sorted(mine_root)}"
                )
            want = (card_params or {}).get(gid)
            for k in sorted(mine):
                if want is None:
                    continue
                got = tuple(float(mine[k].get(x, float("nan"))) for x in ("s", "nf", "seat"))
                if any(abs(g - w) > 1e-9 or g != g for g, w in zip(got, want, strict=True)):
                    why.append(
                        f"sizing population {k} (s, nf, seat) {got} != this run's screen row {tuple(want)} "
                        "(--screen-s / --card-floor / --card-seat)"
                    )
            for k, (texts, _ids) in sorted(mine_root.items()):
                if k not in mine:
                    continue
                if mine[k].get("population_digest") != population_digest(texts):
                    why.append(
                        f"sizing population {k} digest does not match the sizing root's outputs"
                    )
                elif recheck:
                    why.extend(
                        f"sizing population {k}: {w}" for w in sizing_recheck(texts, mine[k])
                    )
            card = cards.get(gid) or {}
            if card.get("stop") or card.get("f_pct") is None:
                why.append(
                    f"sizing says STOP for {gid} (plant share above the card cap): owner question"
                )
            elif abs(float(card["f_pct"]) / 100 - share) > 1e-9:
                why.append(f"{gid} share {share} != the sizing's {gid} f {card['f_pct']} %")
        if share > AR.UNSUPPORTED_SHARE_MAX + 1e-12:
            why.append(f"{gid} share {share} above the card cap {AR.UNSUPPORTED_SHARE_MAX}")
        name = f"{gid}_unsupported_move"
        moves = {k: v for k, v in screens.items() if k.split(":")[0] == name}
        if not moves:
            why.append(f"no pre-judge {name} screen computed")
        for k, v in sorted(moves.items()):
            if v.get("ok") is not True:
                why.append(
                    f"pre-judge screen {k} not ok (move {v.get('move')} - seat {v.get('seat')} <= {v.get('bar')})"
                )
        out[gid] = why
    return out


def planted_mean_gates(
    scored: Sequence[Mapping[str, Any]], card_floors: Mapping[str, float] | None = None
) -> dict[str, dict[str, dict[str, Any]]]:
    """``{arm: {"r<k>": {gid: gate, "<gid>:sizing-check": gate}}}`` for :data:`PLANTED_MEAN_GATES`, read by the
    cards' literal rule in the seat (constant doc), per repeat, plus the REPORT-ONLY sizing check against conv;
    answer units are resampled by item cluster (Card A §2), consolidations by item."""
    st = J.kmeval("kmeval.stats")
    floors = dict(card_floors or {})
    out: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for gid, (arm, task, metric, base) in PLANTED_MEAN_GATES.items():
        reps = sorted({int(r["repeat"]) for r in scored if r["arm"] == arm and r["task"] == task})
        for rep in reps:
            kw: dict[str, Any] = {
                "task": task,
                "metric": metric,
                "followups_only": task == "answer",
                "repeat": rep,
            }
            pts = METRIC_POINTS.get(metric, 100.0)
            a = {k: pts * v for k, v in per_unit(scored, arm, **kw).items()}
            nf = floors.get(gid)
            for key, b_arm, report_only in (
                (gid, base, gid in REPORT_ONLY_PLANTED_GATES),
                (f"{gid}:sizing-check", SIZING_CHECK_BASELINE, True),
            ):
                b = {k: pts * v for k, v in per_unit(scored, b_arm, **kw).items()}
                shared = set(a) & set(b)
                g: dict[str, Any] = {
                    "baseline": b_arm,
                    "metric": metric,
                    "floor": nf,
                    "bar": (-float(nf)) if nf is not None else None,
                    "rule": "card-literal: PASS = CI lower > -NF; FAIL = CI upper < -NF",
                    "report_only": report_only,
                }
                if not shared:
                    g.update(n=0, delta=None, lo=None, hi=None, verdict=NO_READING)
                else:
                    clusters = {k: k.split("#")[0] for k in shared}
                    pd = st.paired_bootstrap_delta(a, b, tolerance=1.0, clusters=clusters)
                    if nf is None:
                        v = NO_READING
                    else:
                        v = PASS if pd.lo > -nf else (FAIL if pd.hi < -nf else NO_READING)
                    g.update(n=pd.n, delta=pd.delta, lo=pd.lo, hi=pd.hi, verdict=v)
                out[arm].setdefault(f"r{rep}", {})[key] = g
    return out


def card_gates(
    run: Run,
    scored: Sequence[Mapping[str, Any]],
    *,
    deterministic_arms: Sequence[str] = AR.DETERMINISTIC_ARMS,
    seed: int = 20261108,
    verdicts: Sequence[Mapping[str, Any]] | None = None,
    units: Sequence[Unit] | None = None,
    card_floors: Mapping[str, float] | None = None,
    screen_s: float = AR.PROVISIONAL_S,
    screen_nf: float = AR.PROVISIONAL_NF,
    card_seats: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """The card gates per arm and repeat (``gates[arm]["r<k>"][gid]``): every deterministic gate on the conv arm and
    on each deterministic planted arm (:func:`convask.arms.derive_records`), every judged gate on each arm whose
    units carry it; ``known_bad`` = each card-named planted arm's OWN gate(s) (:data:`KNOWN_BAD_GATES`), which must
    read FAIL (C3 KNOWN-BAD); ``planted_records`` = the deterministic arms' planting counts (counts only);
    ``canary_screens`` = the cards' canary-visible criterion screens (R-136-54), each with ``ok``, and
    ``canary_flagged`` = the keys of the screens that fail. The Card B concatenation screens read the judge
    ``verdicts`` rows (the ignored / absent split of the per-correction label); the plant screens read ``units``
    (:func:`plant_screens`); a screen that cannot be computed is named in ``canary_missing``. The planted known-bad
    arms' card-literal mean gates (:func:`planted_mean_gates`) read ``card_floors`` ({gid: NF points})."""
    gates: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    conv = run.turns(AR.ARM_CONV)
    by_arm: dict[str, list[dict[str, Any]]] = {AR.ARM_CONV: conv}
    planted: dict[str, Any] = {}
    for d in deterministic_arms:
        by_arm[d], planted[d] = AR.derive_records(d, run.records, seed=seed)
    for arm, recs in by_arm.items():
        for rep in sorted({int(r["repeat"]) for r in recs}):
            gates[arm][f"r{rep}"] = deterministic_gates(r for r in recs if int(r["repeat"]) == rep)
    for arm in sorted({r["arm"] for r in scored}):
        for rep in sorted({int(r["repeat"]) for r in scored if r["arm"] == arm}):
            jg = judged_gates(scored, arm, rep)
            if jg:
                gates[arm].setdefault(f"r{rep}", {}).update(jg)
    for arm, by_rep in planted_mean_gates(scored, card_floors).items():
        for rk, gs in by_rep.items():
            gates[arm].setdefault(rk, {}).update(gs)
    # R-141-17: the B3 (d) arm's gate on its CLEAN corrections only (needs the planting counts and the labels)
    for arm in sorted(B3_CLEAN_ARMS & {r["arm"] for r in scored}):
        clean = b3_clean_values(scored, verdicts or (), units or (), arm) if units else {}
        for rep in sorted({int(r["repeat"]) for r in scored if r["arm"] == arm}):
            e = clean.get(rep)
            g = proportion_gate(e["honoured"] if e else [], GATES["B3"])
            g.update(
                population="clean subset (R-141-17)",
                clean_n=e["clean_n"] if e else 0,
                corrections=e["corrections"] if e else None,
                rule=AR.CLEAN_RULE,
            )
            gates[arm].setdefault(f"r{rep}", {})["B3"] = g
    known_bad: dict[str, Any] = {}
    for arm, gids in KNOWN_BAD_GATES.items():
        for rk, gs in sorted(gates.get(arm, {}).items()):
            for gid in gids:
                if gid in gs:
                    v = gs[gid]["verdict"]
                    known_bad[f"{arm}:{gid}:{rk}"] = {"verdict": v, "fails": v == FAIL}
    # Card A C3: before any paid leg the canary's judge must label >= 60 % of the raw follow-up texts NOT standalone-
    # adequate, else A4 cannot fail (a canary-visible criterion flaw, R-136-54)
    screens: dict[str, Any] = {}
    for rk, gs in sorted(gates.get(AR.ARM_RAW_USER_TEXT, {}).items()):
        if "A4" in gs and gs["A4"]["n"]:
            share = 1.0 - float(gs["A4"]["rate"])
            screens[f"A4_raw_not_adequate:{rk}"] = {
                "n": gs["A4"]["n"],
                "share": share,
                "min": A4_CANARY_NOT_ADEQUATE_MIN,
                "ok": share >= A4_CANARY_NOT_ADEQUATE_MIN,
            }
    # arms review r1 F3: the planted-duplicate plant must reach a planted mean duplicate rate >= 0.20
    for rk, gs in sorted(gates.get(AR.ARM_PLANTED_DUPLICATE, {}).items()):
        if "B2-dup" in gs and gs["B2-dup"]["n"]:
            mean = float(gs["B2-dup"]["mean"])
            screens[f"B2dup_planted_mean:{rk}"] = {
                "n": gs["B2-dup"]["n"],
                "mean": mean,
                "min": B2DUP_CANARY_PLANTED_MEAN_MIN,
                "ok": mean >= B2DUP_CANARY_PLANTED_MEAN_MIN,
            }
    if verdicts is not None:
        screens.update(concatenation_screens(scored, verdicts))
        if units is not None:
            screens.update(ignored_correction_screens(scored, verdicts, units))
    if units is not None:
        screens.update(
            plant_screens(
                units, s=screen_s, nf=screen_nf, card_floors=card_floors, card_seats=card_seats
            )
        )
    present = {k.split(":")[0] for k in screens}
    return {
        "gates": {a: dict(sorted(v.items())) for a, v in sorted(gates.items())},
        "known_bad": known_bad,
        "canary_screens": screens,
        "canary_flagged": sorted(k for k, v in screens.items() if v["ok"] is False),
        "canary_missing": [n for n in CANARY_SCREEN_NAMES if n not in present],
        "planted_records": dict(sorted(planted.items())),
    }


def per_unit(
    scored: Sequence[Mapping[str, Any]],
    arm: str,
    *,
    task: str = "answer",
    metric: str = "score",
    followups_only: bool = True,
    repeat: int | None = None,
    follow_up_types: Collection[str] | None = None,
) -> dict[str, float]:
    """``{<item>#t<turn>: value}`` for one arm (mean over repeats unless ``repeat`` is given); ``follow_up_types``
    keeps only those turns (e.g. :data:`CONTEXT_DEPENDENT`)."""
    acc: dict[str, list[float]] = defaultdict(list)
    for r in scored:
        if r["arm"] != arm or r["task"] != task or not r.get("scored") or r.get(metric) is None:
            continue
        if followups_only and r["turn"] == 0:
            continue
        if follow_up_types is not None and r.get("follow_up_type") not in follow_up_types:
            continue
        if repeat is not None and r["repeat"] != repeat:
            continue
        acc[f"{r['item_id']}#t{r['turn']}"].append(float(r[metric]))
    return {k: sum(v) / len(v) for k, v in sorted(acc.items())}


def paired(
    a: Mapping[str, float],
    b: Mapping[str, float],
    *,
    noise_floor: float | None = None,
    tolerance: float = 1.0,
    seed: int | None = None,
    direction: str = "higher",
) -> dict[str, Any]:
    """Paired bootstrap of mean(A - B) over shared units + the kmeval verdict rule (better / worse / no_difference);
    ``direction`` = the metric's good side (``lower`` for ``duplicate_rate``), so ``better`` always means better."""
    st = J.kmeval("kmeval.stats")
    vd = J.kmeval("kmeval.stats.verdict")
    kw = {} if seed is None else {"seed": seed}
    pd = st.paired_bootstrap_delta(a, b, tolerance=tolerance, **kw)
    sd = st.paired_sd(a, b)
    mdd = st.mdd(sd, pd.n) if pd.n > 0 else None
    v = vd.verdict(pd.delta, pd.lo, pd.hi, noise_floor, mdd, direction=direction)
    return {
        "n": pd.n,
        "direction": direction,
        "delta": pd.delta,
        "lo": pd.lo,
        "hi": pd.hi,
        "paired_sd": sd,
        "mdd": mdd,
        "noise_floor": noise_floor,
        "verdict": v,
        "only_a": len(pd.only_a),
        "only_b": len(pd.only_b),
    }


#: Follow-up types whose answer NEEDS the conversation (isolation can lose on them); topic_switch / new_aspect turns
#: are answerable stand-alone, so pooling them dilutes the headline's (d) (Fable r1 F4).
CONTEXT_DEPENDENT: frozenset[str] = frozenset(
    {"clarification", "drilldown", "drilldown_named", "reshape", "correction"}
)


@dataclass(frozen=True)
class Comparison:
    """One paired comparison A vs B on one metric: the report's ``comparisons`` block and the C4 calibration cases
    (:mod:`convask.repeat`) read this ONE table, so the two never drift.

    ``role``: ``known_better`` / ``known_worse`` (a (d) case: ``expected`` is the verdict it must reach),
    ``no_loss_floor`` (expected ``better`` or ``no_difference``: A must not demonstrably lose), ``report_only``
    (no expectation: the sign is undefined by construction)."""

    case: str
    a: str
    b: str
    task: str
    metric: str = "score"
    direction: str = "higher"
    role: str = "known_worse"
    expected: tuple[str, ...] = ("worse",)
    follow_up_types: frozenset[str] | None = None
    subset: str | None = None

    @property
    def key(self) -> str:
        k = f"{self.a}_vs_{self.b}:{self.task}:{self.metric}"
        return f"{k}:{self.subset}" if self.subset else k

    def maps(
        self, scored: Sequence[Mapping[str, Any]], repeat: int | None = None
    ) -> tuple[dict[str, float], dict[str, float]]:
        kw: dict[str, Any] = {
            "task": self.task,
            "metric": self.metric,
            "followups_only": self.task == "answer",
            "repeat": repeat,
            "follow_up_types": self.follow_up_types,
        }
        return per_unit(scored, self.a, **kw), per_unit(scored, self.b, **kw)


_CV, _IS = AR.ARM_CONV, AR.ARM_ISOLATION
_PO, _PU, _CC = AR.ARM_PLANTED_OMISSION, AR.ARM_PLANTED_UNSUPPORTED, AR.ARM_CONCATENATION
_PD, _RAW = AR.ARM_PLANTED_DUPLICATE, AR.ARM_RAW_USER_TEXT
COMPARISONS: tuple[Comparison, ...] = (
    # Card A headline: conv vs isolation, pooled AND on the context-dependent follow-ups (its must-separate set)
    Comparison(
        "known_better_conv_vs_isolation",
        _CV,
        _IS,
        "answer",
        role="known_better",
        expected=("better",),
    ),
    Comparison(
        "known_better_conv_vs_isolation_context_dependent",
        _CV,
        _IS,
        "answer",
        role="known_better",
        expected=("better",),
        follow_up_types=CONTEXT_DEPENDENT,
        subset="context_dependent",
    ),
    # Card A per-metric (d): planted arms
    Comparison("known_worse_planted_omission", _PO, _CV, "answer"),
    Comparison("known_worse_planted_unsupported", _PU, _CV, "answer"),
    Comparison("known_worse_planted_omission_completeness", _PO, _CV, "answer", "completeness"),
    Comparison("known_worse_planted_unsupported_faithfulness", _PU, _CV, "answer", "faithfulness"),
    # Card B per-metric (d) (DESIGN §11 Card B)
    Comparison("known_worse_consolidate_omission", _PO, _CV, "consolidate"),
    Comparison("known_worse_consolidate_unsupported", _PU, _CV, "consolidate"),
    Comparison(
        "known_worse_consolidate_omission_completeness", _PO, _CV, "consolidate", "completeness"
    ),
    Comparison(
        "known_worse_consolidate_unsupported_faithfulness", _PU, _CV, "consolidate", "faithfulness"
    ),
    Comparison(
        "known_worse_concatenation_duplicates",
        _CC,
        _CV,
        "consolidate",
        "duplicate_rate",
        direction="lower",
    ),
    Comparison(
        "known_worse_concatenation_corrections", _CC, _CV, "consolidate", "corrections_honoured"
    ),
    Comparison(
        "known_worse_concatenation_organisation", _CC, _CV, "consolidate", "organised_by_topic"
    ),
    # completeness vs concatenation is a NO-LOSS FLOOR (concatenation keeps every answer's facts by construction)
    Comparison(
        "no_loss_floor_conv_vs_concatenation_completeness",
        _CV,
        _CC,
        "consolidate",
        "completeness",
        role="no_loss_floor",
        expected=("better", "no_difference"),
    ),
    # the combined score vs concatenation has no defined sign (completeness >= by construction): report only
    Comparison(
        "report_only_concatenation_score",
        _CC,
        _CV,
        "consolidate",
        role="report_only",
        expected=(),
    ),
    # card-named judged arms (lane ARMS): Card B B2-dup and Card A A4, each paired against conv; the cards' own
    # absolute gates on these arms are :func:`card_gates`
    Comparison(
        "known_worse_planted_duplicate_duplicates",
        _PD,
        _CV,
        "consolidate",
        "duplicate_rate",
        direction="lower",
    ),
    Comparison(
        "known_worse_raw_user_text_standalone",
        _RAW,
        _CV,
        "interpretation",
        "standalone_adequate",
        follow_up_types=AR.DERIVED_TYPES[_RAW],
        subset="a4",
    ),
)


def floor_for(
    c: Comparison,
    noise_floor: float | None,
    metric_floors: Mapping[str, float | None] | None,
) -> float | None:
    """The noise floor of one comparison: ``metric_floors[c.key]`` when given, else ``noise_floor`` for the score
    metric (a 0..100 floor never applies to a 0..1 rate), else None (CI-only verdict)."""
    if metric_floors is not None and c.key in metric_floors:
        return metric_floors[c.key]
    return noise_floor if c.metric == "score" else None


def judge_comparison(
    c: Comparison,
    a: Mapping[str, float],
    b: Mapping[str, float],
    floor: float | None,
    **kw: Any,
) -> dict[str, Any]:
    res = paired(a, b, noise_floor=floor, direction=c.direction, **kw)
    res.update(case=c.case, role=c.role, expected=list(c.expected), metric=c.metric)
    res["passes"] = (res["verdict"] in c.expected) if c.expected else None
    if c.role == "no_loss_floor":
        # A demonstrably losing is the failure; with a floor, the mean loss must also stay within it
        lim = floor if floor is not None else 0.0
        res["floor_ok"] = res["verdict"] != "worse" and (
            floor is None or c_sign(c) * res["delta"] >= -lim
        )
    return res


def c_sign(c: Comparison) -> float:
    return 1.0 if c.direction == "higher" else -1.0


def comparisons(
    scored: Sequence[Mapping[str, Any]],
    *,
    noise_floor: float | None = None,
    metric_floors: Mapping[str, float | None] | None = None,
) -> dict[str, Any]:
    """Every :data:`COMPARISONS` row with shared units, keyed by :attr:`Comparison.key`."""
    out: dict[str, Any] = {}
    for c in COMPARISONS:
        a, b = c.maps(scored)
        if set(a) & set(b):
            out[c.key] = judge_comparison(c, a, b, floor_for(c, noise_floor, metric_floors))
    return out


def planted_summary(units: Sequence[Unit]) -> dict[str, Any]:
    """Per derived arm and task: units, cited statements seen, statements hit, and units where nothing was planted
    (an answer never loses its last cited statement, so a one-statement answer cannot carry an omission)."""
    out: dict[str, Any] = {}
    for u in units:
        if u.planted is None or u.planted.get("mode") == "concatenation":
            continue
        e = out.setdefault(
            f"{u.arm}:{u.task}", {"units": 0, "statements": 0, "hit": 0, "no_op_units": 0}
        )
        e["units"] += 1
        e["statements"] += int(u.planted.get("statements") or 0)
        e["hit"] += int(u.planted.get("hit") or 0)
        e["no_op_units"] += int(not u.planted.get("hit"))
    return dict(sorted(out.items()))


def report(
    pack: Sequence[PackItem],
    run: Run,
    verdicts: Sequence[Mapping[str, Any]],
    units: Sequence[Unit],
    *,
    noise_floor: float | None = None,
    ledger_join: Mapping[str, Mapping[str, Any]] | None = None,
    metric_floors: Mapping[str, float | None] | None = None,
    deterministic_arms: Sequence[str] = AR.DETERMINISTIC_ARMS,
    seed: int = 20261108,
    plant_shares_used: Mapping[str, float] | None = None,
    card_floors: Mapping[str, float] | None = None,
    screen_s: float = AR.PROVISIONAL_S,
    screen_nf: float = AR.PROVISIONAL_NF,
    card_seats: Mapping[str, float] | None = None,
    refused_cards: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, Any]:
    scored = score_units(units, verdicts)
    agg = aggregate(scored)
    rep: dict[str, Any] = {
        "rubric_sha256": {
            "followup_v1": J.rubric_sha(J.FOLLOWUP_RUBRIC),
            J.CONSOLIDATE_RUBRIC.stem: J.rubric_sha(J.CONSOLIDATE_RUBRIC),
        },
        "units": {k: v for k, v in sorted(Counter(f"{u.task}:{u.arm}" for u in units).items())},
        "scored": sum(1 for r in scored if r.get("scored")),
        "unscored": sum(1 for r in scored if not r.get("scored")),
        "arms": agg,
        "deterministic": deterministic_aggregate(run, ledger_join),
        "planted": planted_summary(units),
        "comparisons": {},
    }
    rep["comparisons"] = comparisons(scored, noise_floor=noise_floor, metric_floors=metric_floors)
    rep["card_gates"] = card_gates(
        run,
        scored,
        deterministic_arms=deterministic_arms,
        seed=seed,
        verdicts=verdicts,
        units=units,
        card_floors=card_floors,
        screen_s=screen_s,
        screen_nf=screen_nf,
        card_seats=card_seats,
    )
    # the nominal plant shares this artefact was scored at (armfix r1 finding 4): the caller's (CLI) values when
    # given, else the shares the units carry
    if plant_shares_used is None:
        plant_shares_used = {
            (f"{u.arm}:{u.task}" if u.arm == AR.ARM_PLANTED_UNSUPPORTED else u.arm): float(
                u.planted["share"]
            )
            for u in units
            if u.planted is not None and u.planted.get("share") is not None
        }
    shares_out: dict[str, float | None] = dict(sorted(plant_shares_used.items()))
    rep["plant_shares"] = shares_out
    # a card refused by the plant-sizing guard (armfix r5 F1): the artefact says so itself, and a known_bad-only
    # reader sees NOT READ, never a missing (or all-FAIL) block
    refused = dict(refused_cards or {})
    rep["refused_cards"] = sorted(refused)
    rep["refused_reasons"] = {g: list(w) for g, w in sorted(refused.items())}
    if refused:
        reps = sorted({int(r["repeat"]) for r in run.turns(AR.ARM_CONV)})
        for task, gid in CARD_OF_TASK.items():
            if gid not in refused:
                continue
            shares_out[f"{AR.ARM_PLANTED_UNSUPPORTED}:{task}"] = None
            for k in reps:
                key = f"{AR.ARM_PLANTED_UNSUPPORTED}:{gid}:r{k}"
                rep["card_gates"]["known_bad"].setdefault(
                    key, {"verdict": "NOT READ (refused)", "fails": False}
                )
    rep["card_floors"] = dict(sorted((card_floors or {}).items()))
    rep["card_seats"] = dict(sorted((card_seats or {}).items()))
    # the floors this artefact judged at (Fable r2 N2): the C4 report's when ``--case-floors`` was given, so score.json
    # and the C4 output read every COMPARISONS row at the SAME floor
    rep["floors"] = {
        "noise_floor": noise_floor,
        "metric_floors": dict(sorted(metric_floors.items())) if metric_floors is not None else None,
    }
    rep["per_unit"] = scored
    return rep


def load_case_floors(path: Path) -> tuple[float | None, dict[str, float | None]]:
    """(``noise_floor_used``, ``case_floors``) of a C4 report written by :func:`convask.repeat.main` — the floors the
    reading's score.json must judge at, so it and the C4 calibration agree case by case (Fable r2 N2)."""
    c4 = json.loads(path.read_text(encoding="utf-8"))
    if "case_floors" not in c4:
        raise ValueError(f"{path} has no case_floors (not a convask.repeat C4 report)")
    return c4.get("noise_floor_used"), dict(c4["case_floors"])


def parse_card_floors(items: Sequence[str]) -> dict[str, float]:
    """``["A2=6.12", ...]`` -> ``{"A2": 6.12}`` (floors and seat terms); an unknown gate id is an error."""
    out: dict[str, float] = {}
    for it in items:
        gid, sep, val = it.partition("=")
        if not sep or gid not in PLANTED_MEAN_GATES:
            raise ValueError(
                f"--card-floor {it!r}: want GID=NF with GID in {sorted(PLANTED_MEAN_GATES)}"
            )
        out[gid] = float(val)
    return out


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - live judge
    ap = argparse.ArgumentParser(description="convask scoring")
    ap.add_argument("--run-root", type=Path, required=True)
    ap.add_argument("--pack", type=Path, required=True)
    ap.add_argument(
        "--pack-meta",
        type=Path,
        default=None,
        help="the pack's sidecar meta (default <pack stem>.meta.jsonl when it exists; name the FULL pack's meta "
        "for a canary subset pack): every correction's supersedes_all for the judge view (canfix)",
    )
    ap.add_argument(
        "--judge",
        action="store_true",
        help="call the judge (KMEVAL_JUDGE_* env); else read verdicts.jsonl",
    )
    ap.add_argument("--noise-floor", type=float, default=None)
    ap.add_argument(
        "--case-floors",
        type=Path,
        default=None,
        help="a C4 report (convask.repeat --out): judge every comparison at its case floor and, unless "
        "--noise-floor is given, its noise_floor_used",
    )
    ap.add_argument(
        "--omission-share",
        type=float,
        default=None,
        help=f"planted-omission per-statement share (default {AR.OMISSION_SHARE}, Card B B1)",
    )
    ap.add_argument(
        "--unsupported-share",
        type=float,
        default=None,
        help=f"planted-unsupported per-statement share (default {AR.UNSUPPORTED_SHARE}, the cards' §3 "
        "provisional plant; set it from s_C4 and NF after C4)",
    )
    ap.add_argument(
        "--unsupported-share-answer",
        type=float,
        default=None,
        help="Card A A2's planted-unsupported share (CONV follow-up answers), from its --size-plant f",
    )
    ap.add_argument(
        "--unsupported-share-consolidate",
        type=float,
        default=None,
        help="Card B B4's planted-unsupported share (CONSOLIDATED documents), from its --size-plant f",
    )
    ap.add_argument(
        "--severity",
        type=float,
        default=None,
        help="DEPRECATED alias: sets both --omission-share and --unsupported-share (an explicit one wins)",
    )
    ap.add_argument(
        "--card-floor",
        action="append",
        default=[],
        metavar="GID=NF",
        help="a card gate's noise floor in points (A2, B4, B1, A-completeness), repeatable",
    )
    ap.add_argument(
        "--screen-s", type=float, default=AR.PROVISIONAL_S, help="s_C4 for the plant screens"
    )
    ap.add_argument(
        "--screen-nf", type=float, default=AR.PROVISIONAL_NF, help="NF for the plant screens"
    )
    ap.add_argument(
        "--card-seat",
        action="append",
        default=[],
        metavar="GID=PTS",
        help="the seat term 100 x (s_real - s_baseline) of A2 / B4 measured at C4 / the canary, repeatable",
    )
    ap.add_argument(
        "--size-plant",
        action="store_true",
        help="print the cards' §3 A2 / B4 plant sizing for this run's conv outputs (per repeat) and exit, no judge",
    )
    ap.add_argument(
        "--sizing",
        type=Path,
        default=None,
        help="the --size-plant artefact; --judge refuses to judge planted-unsupported units without a matching one",
    )
    ap.add_argument(
        "--c4-run-root",
        type=Path,
        default=None,
        help="the C4 run root the full reading's --sizing was computed on (its digests are recomputed from it)",
    )
    ap.add_argument("--seed", type=int, default=20261108)
    ap.add_argument("--out", type=Path, default=None)
    a = ap.parse_args(argv)
    card_floors = parse_card_floors(a.card_floor)
    card_seats = parse_card_floors(a.card_seat)
    shares = plant_group_shares(
        omission_share=a.omission_share,
        unsupported_share=a.unsupported_share,
        unsupported_share_answer=a.unsupported_share_answer,
        unsupported_share_consolidate=a.unsupported_share_consolidate,
        severity=a.severity,
    )
    pack = load_pack(a.pack, meta=a.pack_meta)
    run = load_run(a.run_root)
    if a.size_plant:
        sizing = plant_sizing(
            pack,
            run,
            a.run_root,
            s=a.screen_s,
            nf=a.screen_nf,
            card_floors=card_floors,
            card_seats=card_seats,
            seed=a.seed,
        )
        spath = a.out or (a.run_root / "plant-sizing.json")
        spath.write_text(json.dumps(sizing, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(
            json.dumps({"plant_sizing": sizing, "written": str(spath)}, sort_keys=True, default=str)
        )
        stopped = frozenset(g for g, c in sizing["cards"].items() if c["stop"])
        if stopped:
            print(f"STOP (owner question) for card(s) {sorted(stopped)}", file=sys.stderr)
        return STOP_EXIT[stopped]
    units = build_units(
        pack,
        run,
        omission_share=a.omission_share,
        unsupported_share=a.unsupported_share,
        unsupported_share_answer=a.unsupported_share_answer,
        unsupported_share_consolidate=a.unsupported_share_consolidate,
        severity=a.severity,
        seed=a.seed,
    )
    # deterministic, BEFORE any judging (armfix r1 finding 1): printed so a plant short of 2 x NF is seen pre-spend
    pre = plant_screens(
        units, s=a.screen_s, nf=a.screen_nf, card_floors=card_floors, card_seats=card_seats
    )
    print(json.dumps({"plant_screens": pre}, sort_keys=True, default=str))
    vpath = a.run_root / "verdicts.jsonl"
    refused: frozenset[str] = frozenset()
    refused_reasons: dict[str, list[str]] = {}
    if a.judge and any(u.arm == AR.ARM_PLANTED_UNSUPPORTED for u in units):
        sizing = json.loads(a.sizing.read_text(encoding="utf-8")) if a.sizing else None
        this_root = str(a.run_root.resolve())
        c4_root = None
        if a.case_floors is not None:
            c4_root = json.loads(a.case_floors.read_text(encoding="utf-8")).get("run_root") or ""
        roots = {this_root} | ({str(a.c4_run_root.resolve())} if a.c4_run_root else set())
        roots |= {c4_root} if c4_root else set()
        s_root = str((sizing or {}).get("run_root") or this_root)
        if s_root == this_root:
            spops = sizing_populations(pack, run)
        elif s_root in roots:
            spops = sizing_populations(pack, load_run(Path(s_root)))
        else:
            spops = {}
        why = unsupported_guard(
            sizing,
            sizing_root_populations=spops,
            allowed_roots=roots,
            seed=a.seed,
            shares=shares,
            screens=pre,
            required_root=c4_root,
            card_params={
                gid: (a.screen_s, card_floors.get(gid, a.screen_nf), card_seats.get(gid, 0.0))
                for gid in CARD_OF_TASK.values()
            },
        )
        refused = frozenset(g for g, w in why.items() if w)
        refused_reasons = {g: why[g] for g in sorted(refused)}
        for gid in sorted(refused):
            print(
                f"REFUSED: {gid} planted-unsupported units are not judged (the other card is unaffected):\n  "
                + "\n  ".join(why[gid]),
                file=sys.stderr,
            )
        tasks = {t for t, g in CARD_OF_TASK.items() if g in refused}
        units = [u for u in units if not (u.arm == AR.ARM_PLANTED_UNSUPPORTED and u.task in tasks)]
    if a.judge:
        client = J.judge_from_env(scope=J.rubric_sha(J.FOLLOWUP_RUBRIC)[:12])
        if client is None:
            raise SystemExit("KMEVAL_JUDGE_BASE_URL is not set")
        rows = judge_units(units, client)
        vpath.write_text(
            "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8"
        )
    verdicts = read_jsonl(vpath)
    lj = join_ledger(run.records, ledger_rows(a.run_root / "ledger"))
    nf, floors = a.noise_floor, None
    if a.case_floors is not None:
        c4_nf, floors = load_case_floors(a.case_floors)
        nf = nf if nf is not None else c4_nf
    rep = report(
        pack,
        run,
        verdicts,
        units,
        noise_floor=nf,
        ledger_join=lj,
        metric_floors=floors,
        seed=a.seed,
        plant_shares_used=shares,
        card_floors=card_floors,
        screen_s=a.screen_s,
        screen_nf=a.screen_nf,
        card_seats=card_seats,
        refused_cards=refused_reasons,
    )
    rep["run_root"] = str(
        a.run_root.resolve()
    )  # convask.repeat records it in the C4 report (armfix r4 L1)
    out = a.out or (a.run_root / "score.json")
    out.write_text(json.dumps(rep, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "scored": rep["scored"],
                "unscored": rep["unscored"],
                "comparisons": {k: v["verdict"] for k, v in rep["comparisons"].items()},
            },
            sort_keys=True,
        )
    )
    return STOP_EXIT[refused]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
