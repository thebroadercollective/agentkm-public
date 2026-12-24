"""The conv-ask READING RUNBOOK (lane READING, session 141; R-141-17 / R-141-18): the whole scoring side of the full
reading, step by step, from a FINISHED driver run root, writing every TEST CARD evidence file at the path and key line
the cards cite (``grep -h "EVIDENCE:" docs/plans/session-141/conv-ask/TEST-CARD-*.md``).

Run-root layout (the full reading's generation, scratchpad full/gen.sh): conv repeats r0, r1, r2 and isolation
repeats r0, r1 in ONE root; r0 / r1 = leg A (the MAIN run and the C4 rerun pair), conv r2 = leg B, the HELD-OUT
replicate, which never sets a floor.

Steps (``--steps`` names a subset, in this order; each reads the earlier steps' files from ``--out``):

* ``pre`` (zero cost, before any paid leg): C1 rendering-only irrelevance audit on the stored conv outputs, the pack
  manifest (C2 COUNTS), the frozen-answer audit's record part, the per-step judge budget (printed and checked against
  the approved frozen-pack cost);
* ``a`` MAIN judging: every unit of conv r0 / r1 (+ derived arms) and isolation r0 / r1, except planted-unsupported
  (its share is sized after C4), at the default judge cache; pass-1 score;
* ``b`` JUDGE REPEAT: the same units, an independent cache-off judging (``KMEVAL_JUDGE_CACHE_SALT`` =
  :data:`SALT_REPEAT`);
* ``c`` C4: the judge-inclusive replicate pair (r0 from judging a, r1 from judging b) -> ``c4.json``
  (:func:`convask.repeat.c4_report`) + the cards' class floors (:func:`c4_floors`); per-card plant sizing on the C4
  root (s_C4, NF, seat from C4; :func:`convask.score.plant_sizing`), the R-141-17 B3 clean subset; the STOP rule
  (exit :data:`STOP_EXIT`: a STOPPED card's later steps are skipped and reported, never silently continued);
* ``d`` PASS 2: the planted-unsupported units at the sized shares are judged (main cache), the scorer's sizing guard
  re-run, then score with the C4 case floors and ``card_floors`` A8 = NF_TS, A2 = NF_A2, B4 = NF_B4, B1 = NF_B1 ->
  gates and known_bad; the main / rerun / known-worse WHOLE verdicts (:mod:`convask.verdict`) and their P_same;
* ``e`` C3 KNOWN-GOOD: the held-out conv r2 judged fresh (:data:`SALT_HELDOUT`), read in the CONV seat against
  isolation r0 (Card A) and its consolidations against its concatenation (Card B), under the whole rule;
* ``f`` DETERMINISM: pass 2 and the whole verdicts re-computed twice from the frozen inputs, byte-identical required;
* ``g`` EVIDENCE: the card evidence files + a counts-only summary (``calibration/summary.txt``). A part no tool can
  compute (C1 attribution by cause, the Fable audit of corrections) is written ``PENDING REVIEW``, never invented.

Each judging step prints ``JUDGE-CALLS step <s>: <n>`` BEFORE any call and refuses (exit :data:`EXIT_BUDGET`) when n
exceeds that step's budget by more than :data:`BUDGET_TOLERANCE`; the budgets are the cost model's per-step split
(:func:`step_budgets`, :func:`convask.cost.judge_units_per_run`) and their sum must not exceed the approved total
(:data:`APPROVED_COST`, "SUM judge calls"). No text is written outside ``--out`` (which holds verdicts: labels and
ids only) and the evidence files (counts only).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from convask import arms as AR
from convask import cost as C
from convask import judge as J
from convask import repeat as RP
from convask import score as S
from convask import verdict as V
from convask.pack_schema import PackItem, load_pack, pack_sha
from convask.score import Run, Unit

REPO = Path(__file__).resolve().parents[3]
CONV_ASK = REPO / "eval" / "reports" / "session-141" / "conv-ask"
#: The approved frozen-pack cost (R-141-18): its "SUM judge calls" line is the whole reading's judge budget.
APPROVED_COST = CONV_ASK / "canfix" / "probes" / "p04_cost_frozen_pack.head.out"
MANIFEST_COUNTS = CONV_ASK / "pack" / "run" / "assemble-v1-counts.json"
SALT_REPEAT = "convask-reading-c4-judge-repeat"
SALT_HELDOUT = "convask-reading-heldout-fresh"
MAIN_REPEATS: tuple[int, ...] = (0, 1)
HELDOUT_REPEAT = 2
BUDGET_TOLERANCE = 0.05
#: Card A / Card B §4: gateway or judge errors on more than this share of calls void the reading (NO READING).
ERROR_SHARE_MAX = 0.02
STEPS: tuple[str, ...] = ("pre", "a", "b", "c", "d", "e", "f", "g")
STOP_EXIT: dict[frozenset[str], int] = {
    frozenset(): 0,
    frozenset({"A"}): 21,
    frozenset({"B"}): 22,
    frozenset({"A", "B"}): 23,
}
EXIT_BUDGET = 30
EXIT_INPUT = 31
CARD_TASKS: dict[str, frozenset[str]] = {
    "A": frozenset({"answer", "interpretation"}),
    "B": frozenset({"consolidate"}),
}
CARD_NAME = {"A": "followup", "B": "consolidate"}
PU = AR.ARM_PLANTED_UNSUPPORTED

JudgeFactory = Callable[[str | None], Any]


class Refused(Exception):
    """A step refused: ``exit_code`` = :data:`EXIT_BUDGET` (judge budget) or :data:`EXIT_INPUT` (a missing input)."""

    def __init__(self, message: str, exit_code: int = 31) -> None:
        super().__init__(message)
        self.exit_code = exit_code


# ------------------------------------------------------------------------------------------------ inputs


@dataclass
class Ctx:
    run_root: Path
    pack_path: Path
    meta_path: Path | None
    out: Path
    evidence: Path
    judge_factory: JudgeFactory
    approved_cost: Path = APPROVED_COST
    manifest_counts: Path = MANIFEST_COUNTS
    seed: int = 20261108
    n_outer: int = 2000
    n_inner: int = 1000
    n_boot: int = V.N_BOOT
    log: Callable[[str], None] = print
    #: PROBE-ONLY (the CLI cannot set it): cards whose STOP is recorded but not honoured, so a dry run on a small
    #: fixture still exercises the stopped card's later steps; every evidence file of such a card says so
    ignore_stops: frozenset[str] = frozenset()
    _pack: list[PackItem] | None = field(default=None, repr=False)
    _run: Run | None = field(default=None, repr=False)

    @property
    def pack(self) -> list[PackItem]:
        if self._pack is None:
            self._pack = load_pack(self.pack_path, meta=self.meta_path)
        return self._pack

    @property
    def run(self) -> Run:
        if self._run is None:
            self._run = S.load_run(self.run_root)
        return self._run

    def meta(self) -> dict[str, dict[str, Any]]:
        p = self.meta_path or self.pack_path.with_name(self.pack_path.stem + ".meta.jsonl")
        return {str(r["item_id"]): r for r in S.read_jsonl(p)} if p.exists() else {}

    def path(self, name: str) -> Path:
        return self.out / name

    def write_json(self, name: str, obj: Any) -> Path:
        p = self.path(name)
        p.write_text(
            json.dumps(obj, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8"
        )
        return p

    def read_json(self, name: str) -> Any:
        p = self.path(name)
        if not p.exists():
            raise Refused(f"missing {p}: run the step that writes it first")
        return json.loads(p.read_text(encoding="utf-8"))

    def write_rows(self, name: str, rows: Sequence[Mapping[str, Any]]) -> None:
        self.path(name).write_text(
            "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8"
        )

    def read_rows(self, name: str) -> list[dict[str, Any]]:
        p = self.path(name)
        if not p.exists():
            raise Refused(f"missing {p}: run the step that writes it first")
        return S.read_jsonl(p)


def filter_run(run: Run, repeats: Sequence[int], arms: Sequence[str] | None = None) -> Run:
    """The records and texts of the given repeats (and arms); records without a repeat are kept."""
    reps = set(repeats)

    def keep(r: Mapping[str, Any]) -> bool:
        rep = r.get("repeat")
        return (rep is None or int(rep) in reps) and (arms is None or r.get("arm") in (None, *arms))

    return Run(
        [r for r in run.records if keep(r)],
        {k: v for k, v in run.texts.items() if k[1] in reps and (arms is None or k[2] in arms)},
    )


def recorded_stops(ctx: Ctx) -> frozenset[str]:
    p = ctx.path("stops.json")
    if not p.exists():
        return frozenset()
    return frozenset(c for c, why in json.loads(p.read_text()).items() if why)


def stops(ctx: Ctx) -> frozenset[str]:
    """The STOPPED cards whose later steps are skipped (the recorded STOPs minus a probe's ``ignore_stops``)."""
    return recorded_stops(ctx) - ctx.ignore_stops


def leg_faults(root: Path) -> list[str]:
    """An instrument fault per voided leg (run.json / run-legA.json / run-legB.json ``state`` void)."""
    out = []
    for name in ("run.json", "run-legA.json", "run-legB.json"):
        p = root / name
        if p.exists() and json.loads(p.read_text()).get("state") == "void":
            out.append(f"{name}: leg VOID (engine identity changed)")
    return out


def turn_error_faults(run: Run, repeats: Sequence[int]) -> list[str]:
    turns = [
        r for r in run.records if r.get("type") == "turn" and int(r.get("repeat", -1)) in repeats
    ]
    bad = sum(1 for r in turns if not r.get("ok"))
    if turns and bad / len(turns) > ERROR_SHARE_MAX:
        return [f"{bad} of {len(turns)} turns errored (> {ERROR_SHARE_MAX:.0%})"]
    return []


def judge_faults(rows: Sequence[Mapping[str, Any]], step: str) -> list[str]:
    out = []
    bad = sum(1 for r in rows if not r.get("ok"))
    if rows and bad / len(rows) > ERROR_SHARE_MAX:
        out.append(
            f"step {step}: {bad} of {len(rows)} judge calls failed (> {ERROR_SHARE_MAX:.0%})"
        )
    if any(r.get("identity_drift") for r in rows):
        out.append(f"step {step}: judge identity drift")
    return out


# ------------------------------------------------------------------------------------------------ budget


def approved_total(path: Path) -> int:
    m = re.search(r"^SUM judge calls (\d+)$", path.read_text(encoding="utf-8"), re.M)
    if not m:
        raise Refused(f"{path} has no 'SUM judge calls' line")
    return int(m.group(1))


def step_budgets(pack: Sequence[PackItem]) -> dict[str, int]:
    """The cost model's per-step split (:func:`convask.cost.judge_units_per_run` per arm set, x repeats)."""
    judged = [d for d in AR.JUDGED_DERIVED_ARMS]

    def units(live: Sequence[str], derived: Sequence[str]) -> int:
        return sum(C.judge_units_per_run(pack, live, derived).values())

    conv_no_pu = units([AR.ARM_CONV], [d for d in judged if d != PU])
    iso = units([AR.ARM_ISOLATION], [])
    pu_only = units([AR.ARM_CONV], [PU]) - units([AR.ARM_CONV], [])
    held = units([AR.ARM_CONV], [AR.ARM_CONCATENATION])
    main = len(MAIN_REPEATS) * (conv_no_pu + iso)
    return {"a": main, "b": main, "d": len(MAIN_REPEATS) * pu_only, "e": held}


def check_budget(ctx: Ctx, step: str, count: int) -> None:
    budgets = step_budgets(ctx.pack)
    total = approved_total(ctx.approved_cost)
    cap = budgets[step] * (1 + BUDGET_TOLERANCE)
    ctx.log(
        f"JUDGE-CALLS step {step}: {count} (step budget {budgets[step]}, refuse above {cap:.0f}; "
        f"approved total {total}, plan sum {sum(budgets.values())})"
    )
    if sum(budgets.values()) > total * (1 + BUDGET_TOLERANCE):
        raise Refused(
            f"the step budgets sum {sum(budgets.values())} exceeds the approved total {total}",
            EXIT_BUDGET,
        )
    if count > cap:
        raise Refused(
            f"step {step}: {count} judge calls exceed the step budget {budgets[step]} by > 5 %",
            EXIT_BUDGET,
        )


def judge(ctx: Ctx, step: str, units: Sequence[Unit], salt: str | None) -> list[dict[str, Any]]:
    check_budget(ctx, step, len(units))
    if not units:
        return []
    client = ctx.judge_factory(salt)
    if client is None:
        raise Refused("no judge client (KMEVAL_JUDGE_BASE_URL is not set)")
    return S.judge_units(units, client)


def live_judge_factory(salt: str | None) -> Any:  # pragma: no cover - live
    env = dict(os.environ)
    env.pop("KMEVAL_JUDGE_CACHE_SALT", None)
    if salt:
        env["KMEVAL_JUDGE_CACHE_SALT"] = salt
    return J.kmeval("kmeval.judge.client").judge_from_env(
        env, scope=J.rubric_sha(J.FOLLOWUP_RUBRIC)[:12]
    )


# ------------------------------------------------------------------------------------------------ C4 floors


def _nf(
    scored: Sequence[Mapping[str, Any]],
    task: str,
    metric: str,
    types: frozenset[str] | None = None,
    pts: float = 1.0,
    items: frozenset[str] | None = None,
    reps: tuple[int, int] = (0, 1),
    arm: str = AR.ARM_CONV,
) -> float | None:
    kw: dict[str, Any] = {"task": task, "metric": metric, "followups_only": task == "answer"}
    a = S.per_unit(scored, arm, repeat=reps[0], follow_up_types=types, **kw)
    b = S.per_unit(scored, arm, repeat=reps[1], follow_up_types=types, **kw)
    if items is not None:
        a = {k: v for k, v in a.items() if k.split("#")[0] in items}
        b = {k: v for k, v in b.items() if k.split("#")[0] in items}
    shared = sorted(set(a) & set(b))
    if len({k.split("#")[0] for k in shared}) < 2:
        return None
    nf = J.kmeval("kmeval.stats").noise_floor(
        {k: pts * a[k] for k in shared},
        {k: pts * b[k] for k in shared},
        tolerance=1.0,
        clusters={k: k.split("#")[0] for k in shared},
    )
    return float(nf.value)


def _lower_mean(
    scored: Sequence[Mapping[str, Any]], arm: str, task: str, metric: str, reps: Sequence[int]
) -> float | None:
    vals = {
        f"{r['item_id']}#r{r['repeat']}#t{r['turn']}": float(r[metric])
        for r in scored
        if r["arm"] == arm
        and r["task"] == task
        and r.get("scored")
        and r.get(metric) is not None
        and r["repeat"] in reps
        and not (task == "answer" and r["turn"] == 0)
    }
    if len({k.split("#")[0] for k in vals}) < 2:
        return None
    _m, lo, _hi = J.kmeval("kmeval.stats").bootstrap_mean(
        vals, clusters={k: k.split("#")[0] for k in vals}
    )
    return float(lo)


def _mean(scored: Sequence[Mapping[str, Any]], arm: str, task: str, metric: str) -> float | None:
    xs = [
        float(r[metric])
        for r in scored
        if r["arm"] == arm
        and r["task"] == task
        and r.get("scored")
        and r.get(metric) is not None
        and not (task == "answer" and r["turn"] == 0)
    ]
    return sum(xs) / len(xs) if xs else None


def c4_floors(
    c4_set: Sequence[Mapping[str, Any]], meta: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    """The cards' §3 floors from the judge-inclusive C4 replicate pair (conv r0 vs r1, item-cluster resampled), the
    plant-sizing inputs s_C4 (the LOWER 95 % item-resampled bound of the C4 conv replicates' supported share) and the
    seat terms (100 x (faithfulness of the real arm - the card's baseline arm), C4 rows pooled)."""
    p1 = V.p1_cells(meta)
    out: dict[str, Any] = {
        "NF_Q": _nf(c4_set, "answer", "score", V.CLASS_Q),
        "NF_S": _nf(c4_set, "answer", "score", V.CLASS_S),
        "NF_TS": _nf(c4_set, "answer", "score", V.CLASS_TS),
        "NF_A2": _nf(c4_set, "answer", "faithfulness", None, 100.0),
        "NF_P1": {
            lang: _nf(
                c4_set,
                "answer",
                "score",
                V.CLASS_Q,
                items=frozenset(i for i, lg in p1.items() if lg == lang),
            )
            for lang in sorted(set(p1.values()))
        },
        "NF_B1": _nf(c4_set, "consolidate", "completeness", None, 100.0),
        "NF_B4": _nf(c4_set, "consolidate", "faithfulness", None, 100.0),
        "s_C4": {
            "A2": _lower_mean(c4_set, AR.ARM_CONV, "answer", "faithfulness", MAIN_REPEATS),
            "B4": _lower_mean(c4_set, AR.ARM_CONV, "consolidate", "faithfulness", MAIN_REPEATS),
        },
    }

    def seat(x: float | None, y: float | None) -> float | None:
        return None if x is None or y is None else 100.0 * (x - y)

    out["seat"] = {
        "A2": seat(
            _mean(c4_set, AR.ARM_CONV, "answer", "faithfulness"),
            _mean(c4_set, AR.ARM_ISOLATION, "answer", "faithfulness"),
        ),
        "B4": seat(
            _mean(c4_set, AR.ARM_CONV, "consolidate", "faithfulness"),
            _mean(c4_set, AR.ARM_CONCATENATION, "consolidate", "faithfulness"),
        ),
    }
    return out


def judge_only_floors(
    scored_a: Sequence[Mapping[str, Any]], scored_b: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """C1 attribution (deterministic part): the floor of the SAME units judged twice (judging a vs b, per repeat),
    i.e. the judging share of the replicate floor."""
    out: dict[str, Any] = {}
    for rep in MAIN_REPEATS:
        both = [{**r, "repeat": 0} for r in scored_a if r["repeat"] == rep] + [
            {**r, "repeat": 1} for r in scored_b if r["repeat"] == rep
        ]
        out[f"r{rep}"] = {
            "NF_Q": _nf(both, "answer", "score", V.CLASS_Q),
            "NF_A2": _nf(both, "answer", "faithfulness", None, 100.0),
            "NF_B1": _nf(both, "consolidate", "completeness", None, 100.0),
            "NF_B4": _nf(both, "consolidate", "faithfulness", None, 100.0),
        }
    return out


def b3_subset(units: Sequence[Unit]) -> dict[str, Any]:
    """R-141-17 per repeat: corrections, clean n, and whether the known-bad can FAIL there (Wilson upper of 0/n <
    the bar)."""
    wil = J.kmeval("kmeval.stats").wilson
    per: dict[int, list[int]] = defaultdict(lambda: [0, 0])
    for u in units:
        if u.arm == AR.ARM_PLANTED_IGNORED_CORRECTION and u.planted:
            per[u.repeat][0] += int(u.planted.get("corrections") or 0)
            per[u.repeat][1] += int(u.planted.get("clean_n") or 0)
    bar = S.GATES["B3"].bar
    out = {}
    for rep, (n, c) in sorted(per.items()):
        hi = wil(0, c)[1] if c else 1.0
        out[f"r{rep}"] = {
            "corrections": n,
            "clean_n": c,
            "upper_at_0": hi,
            "can_fail": c > 0 and hi < bar,
        }
    why = [
        f"B3 clean subset {rk}: n {e['clean_n']} of {e['corrections']} cannot FAIL (Wilson upper of 0/n "
        f"{e['upper_at_0']:.3f} >= {bar}): owner design question (R-141-17)"
        for rk, e in out.items()
        if not e["can_fail"]
    ]
    return {"rule": AR.CLEAN_RULE, "per_repeat": out, "cannot_certify": why}


def b3_cannot_certify(ctx: Ctx) -> list[str]:
    p = ctx.path("b3-subset.json")
    return list(json.loads(p.read_text()).get("cannot_certify") or []) if p.exists() else []


# ------------------------------------------------------------------------------------------------ C1 / C2


def _perturb(row: Mapping[str, Any], kind: str) -> dict[str, Any]:
    md = str(row.get("markdown") or "")
    blocks = [dict(b) for b in row.get("blocks") or ()]
    if kind == "whitespace":
        md = "\n".join(ln + "  " for ln in md.split("\n")).replace("\n\n", "\n\n\n")
    elif kind == "cite_spacing":
        md = re.sub(r"\[(\d+)\]", r"[ \1 ]", md)
    elif kind == "heading_level":
        md = re.sub(r"(?m)^(#{1,5}) ", r"\1# ", md)
    elif kind == "list_marker":
        md = re.sub(r"(?m)^(\s*)- ", r"\1* ", md)
    elif kind == "key_order":
        return {k: row[k] for k in reversed(list(row))} | {
            "blocks": [{k: b[k] for k in reversed(list(b))} for b in blocks]
        }
    elif kind == "source_rail":
        blocks = list(reversed(blocks))
    elif kind == "renumber":
        md = re.sub(r"\[(\d+)\]", lambda m: f"[{int(m.group(1)) + 100}]", md)
        for b in blocks:
            b["n"] = int(b["n"]) + 100
    return {**dict(row), "markdown": md, "blocks": blocks}


#: C1 IRRELEVANT-PAIRS as the cards operationalise it (lane READING r1): these give a BYTE-IDENTICAL judge view ...
BYTE_IDENTICAL: tuple[str, ...] = (
    "whitespace",
    "cite_spacing",
    "source_rail",
    "key_order",
    "renumber",
)
#: ... and these an identical view MINUS ``answer`` (statements, cites, sources and checklist identical).
STRUCTURE_ONLY: tuple[str, ...] = ("heading_level", "list_marker")
PERTURBATIONS: tuple[str, ...] = BYTE_IDENTICAL + STRUCTURE_ONLY


def _structure(view: Mapping[str, Any]) -> str:
    return J.canonical_json({k: v for k, v in view.items() if k != "answer"})


def c1_irrelevance(pack: Sequence[PackItem], run: Run) -> dict[str, Any]:
    """Card A / B C1 IRRELEVANT-PAIRS (zero cost): each stored conv follow-up answer / consolidation re-rendered with
    ONE irrelevant change. :data:`BYTE_IDENTICAL` perturbations must leave the judge VIEW (what the judge reads; the
    cache key hashes it) byte-identical; :data:`STRUCTURE_ONLY` ones the view minus ``answer``. Counts per
    perturbation; no judge call."""
    items = {i.item_id: i for i in pack}
    tally: dict[str, dict[str, Counter[str]]] = {
        "A": defaultdict(Counter),
        "B": defaultdict(Counter),
    }
    for (iid, rep, arm, turn), row in sorted(run.texts.items()):
        it = items.get(iid)
        if it is None or arm != AR.ARM_CONV:
            continue
        users = [
            str(
                (run.texts.get((iid, rep, arm, str(i))) or {}).get("user_text")
                or it.turns[i].user_text
            )
            for i in range(len(it.turns))
        ]
        if turn == S.CONSOLIDATE:
            if it.consolidate is None:
                continue
            card, make = "B", (lambda r, it=it, users=users: J.consolidate_view(it, r, users))
        elif int(turn) > 0:
            k = int(turn)
            card, make = (
                "A",
                (lambda r, it=it, k=k, users=users: J.answer_view(it, k, r, users[:k])),
            )
        else:
            continue
        v0 = make(row)
        base, struct = J.canonical_json(v0), _structure(v0)
        for kind in PERTURBATIONS:
            v1 = make(_perturb(row, kind))
            same = (
                (J.canonical_json(v1) == base)
                if kind in BYTE_IDENTICAL
                else (_structure(v1) == struct)
            )
            tally[card][kind]["identical" if same else "changed"] += 1
    out: dict[str, Any] = {}
    for card, by in tally.items():
        n = max((sum(c.values()) for c in by.values()), default=0)
        out[card] = {
            "units": n,
            "per_perturbation": {k: dict(sorted(c.items())) for k, c in sorted(by.items())},
            "comparison": {
                k: ("byte-identical view" if k in BYTE_IDENTICAL else "view minus answer")
                for k in by
            },
            "all_identical": n > 0 and all(c.get("changed", 0) == 0 for c in by.values()),
        }
    return out


def manifest(ctx: Ctx) -> dict[str, Any]:
    """C2 COUNTS: the frozen pack's assemble counts (counts only), with the pack sha checked."""
    counts = json.loads(ctx.manifest_counts.read_text(encoding="utf-8"))
    sha = pack_sha(ctx.pack_path)
    return {
        **counts,
        "source": str(ctx.manifest_counts.relative_to(REPO))
        if ctx.manifest_counts.is_relative_to(REPO)
        else str(ctx.manifest_counts),
        "pack_sha256_read": sha,
        "pack_sha256_matches": sha == counts.get("pack_sha256"),
    }


# ------------------------------------------------------------------------------------------------ steps


def step_pre(ctx: Ctx) -> int:
    run = ctx.run
    ctx.write_json("c1-irrelevance.json", c1_irrelevance(ctx.pack, run))
    ctx.write_json("pack-manifest.json", manifest(ctx))
    budgets = step_budgets(ctx.pack)
    total = approved_total(ctx.approved_cost)
    plan = {"budgets": budgets, "plan_sum": sum(budgets.values()), "approved_total": total}
    ctx.write_json("budget.json", plan)
    ctx.log(f"BUDGET per step {budgets} sum {plan['plan_sum']} approved {total}")
    reps = sorted({int(r["repeat"]) for r in run.turns()})
    ctx.log(f"repeats in the run root: {reps}")
    if plan["plan_sum"] > total * (1 + BUDGET_TOLERANCE):
        raise Refused(f"plan sum {plan['plan_sum']} above the approved total {total}", EXIT_BUDGET)
    return 0


def main_units(ctx: Ctx, **shares: float | None) -> list[Unit]:
    return S.build_units(ctx.pack, filter_run(ctx.run, MAIN_REPEATS), seed=ctx.seed, **shares)


def step_a(ctx: Ctx) -> int:
    units = [u for u in main_units(ctx) if u.arm != PU]
    rows = judge(ctx, "a", units, None)
    ctx.write_rows("verdicts-a.jsonl", rows)
    rep = S.report(ctx.pack, filter_run(ctx.run, MAIN_REPEATS), rows, units, seed=ctx.seed)
    ctx.write_json("score-pass1.json", rep)
    return 0


def step_b(ctx: Ctx) -> int:
    units = [u for u in main_units(ctx) if u.arm != PU]
    rows = judge(ctx, "b", units, SALT_REPEAT)
    ctx.write_rows("verdicts-b.jsonl", rows)
    return 0


def _c4_set(
    units: Sequence[Unit], va: Sequence[Mapping[str, Any]], vb: Sequence[Mapping[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    sa, sb = S.score_units(units, va), S.score_units(units, vb)
    return [r for r in sa if r["repeat"] == 0] + [r for r in sb if r["repeat"] == 1], sa, sb


def _sizing(ctx: Ctx, floors: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, list[str]]]:
    run_main = filter_run(ctx.run, MAIN_REPEATS)
    why: dict[str, list[str]] = {"A2": [], "B4": []}
    merged: dict[str, Any] = {
        "kind": "convask-plant-sizing",
        "run_root": str(ctx.run_root.resolve()),
        "seed": ctx.seed,
        "s": {},
        "margin_pts": S.SIZING_MARGIN_PTS,
        "populations": {},
        "cards": {},
        "repeats": list(MAIN_REPEATS),
    }
    for gid, nf_key in (("A2", "NF_A2"), ("B4", "NF_B4")):
        s = floors["s_C4"].get(gid)
        nf = floors.get(nf_key)
        seat = floors["seat"].get(gid)
        if s is None or nf is None or seat is None:
            why[gid].append(f"{gid}: C4 did not write s_C4 / {nf_key} / seat")
            merged["cards"][gid] = {"stop": True, "f_pct": None, "populations": []}
            continue
        sz = S.plant_sizing(
            ctx.pack,
            run_main,
            ctx.run_root,
            s=s,
            nf=nf,
            card_floors={gid: nf},
            card_seats={gid: seat},
            seed=ctx.seed,
        )
        merged["s"][gid] = s
        merged["populations"].update(
            {k: v for k, v in sz["populations"].items() if k.split(":")[0] == gid}
        )
        merged["cards"][gid] = sz["cards"][gid]
        if sz["cards"][gid]["stop"]:
            why[gid].append(
                f"{gid}: plant share above the card cap {AR.UNSUPPORTED_SHARE_MAX:.0%} (owner question)"
            )
    return merged, why


def step_c(ctx: Ctx) -> int:
    units = [u for u in main_units(ctx) if u.arm != PU]
    va, vb = ctx.read_rows("verdicts-a.jsonl"), ctx.read_rows("verdicts-b.jsonl")
    c4_set, sa, sb = _c4_set(units, va, vb)
    c4 = RP.c4_report(c4_set, run_root=str(ctx.run_root.resolve()))
    ctx.write_json("c4.json", c4)
    floors = c4_floors(c4_set, ctx.meta())
    floors["judge_only"] = judge_only_floors(sa, sb)
    ctx.write_json("floors.json", floors)
    sizing, why = _sizing(ctx, floors)
    ctx.write_json("plant-sizing.json", sizing)
    b3 = b3_subset(units)
    ctx.write_json("b3-subset.json", b3)
    # only the B4 plant-share cap STOPs Card B (exit 22 / 23); a B3 clean subset that cannot FAIL is recorded
    # "cannot certify (owner design question)", Card B CONTINUES and B3's whole-rule contribution is NO READING
    stop = {"A": list(why["A2"]), "B": list(why["B4"])}
    ctx.write_json("stops.json", stop)
    for x in b3["cannot_certify"]:
        ctx.log(f"B3 CANNOT CERTIFY (owner design question; Card B continues, B3 NO READING): {x}")
    for card, w in stop.items():
        for x in w:
            ctx.log(f"STOP card {card}: {x}")
    ctx.log(
        f"C4 floors NF_Q {floors['NF_Q']} NF_S {floors['NF_S']} NF_TS {floors['NF_TS']} NF_A2 {floors['NF_A2']} "
        f"NF_B1 {floors['NF_B1']} NF_B4 {floors['NF_B4']}; sizing f A2 {sizing['cards']['A2'].get('f_pct')} "
        f"B4 {sizing['cards']['B4'].get('f_pct')}; B3 clean {[e['clean_n'] for e in b3['per_repeat'].values()]}"
    )
    return STOP_EXIT[frozenset(c for c, w in stop.items() if w)]


def _shares(sizing: Mapping[str, Any]) -> dict[str, float | None]:
    def f(gid: str) -> float | None:
        c = sizing["cards"].get(gid) or {}
        return None if c.get("stop") or c.get("f_pct") is None else float(c["f_pct"]) / 100

    return {"unsupported_share_answer": f("A2"), "unsupported_share_consolidate": f("B4")}


def _card_floors(floors: Mapping[str, Any]) -> dict[str, float]:
    m = {
        "A8": floors.get("NF_TS"),
        "A2": floors.get("NF_A2"),
        "B4": floors.get("NF_B4"),
        "B1": floors.get("NF_B1"),
    }
    return {k: float(v) for k, v in m.items() if v is not None}


def _card_seats(floors: Mapping[str, Any]) -> dict[str, float]:
    return {k: float(v) for k, v in floors["seat"].items() if v is not None}


def _screens(units: Sequence[Unit], floors: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for gid in ("A2", "B4"):
        s = floors["s_C4"].get(gid)
        if s is None:
            continue
        scr = S.plant_screens(
            units, s=s, card_floors=_card_floors(floors), card_seats=_card_seats(floors)
        )
        out.update({k: v for k, v in scr.items() if k.startswith(f"{gid}_")})
    return out


def pass2(ctx: Ctx, pu_rows: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """The pass-2 score report (also the determinism step's re-scoring): pure function of the frozen files."""
    floors = ctx.read_json("floors.json")
    sizing = ctx.read_json("plant-sizing.json")
    c4 = ctx.read_json("c4.json")
    stopped = stops(ctx)
    shares = {k: v for k, v in _shares(sizing).items() if v is not None}
    units = main_units(ctx, **shares)
    refused = set(ctx.read_json("refused.json")) if ctx.path("refused.json").exists() else set()
    skip = {t for card in stopped for t in CARD_TASKS[card]} | {
        t for t, g in S.CARD_OF_TASK.items() if g in refused
    }
    units = [
        u
        for u in units
        if not (u.arm == PU and (u.task in skip or u.task not in shares_tasks(shares)))
    ]
    verdicts = ctx.read_rows("verdicts-a.jsonl") + list(
        pu_rows if pu_rows is not None else ctx.read_rows("verdicts-d.jsonl")
    )
    s_a = floors["s_C4"].get("A2") or AR.PROVISIONAL_S
    rep = S.report(
        ctx.pack,
        filter_run(ctx.run, MAIN_REPEATS),
        verdicts,
        units,
        noise_floor=c4.get("noise_floor_used"),
        metric_floors=c4.get("case_floors"),
        seed=ctx.seed,
        card_floors=_card_floors(floors),
        screen_s=s_a,
        card_seats=_card_seats(floors),
    )
    # each card's plant screen at its OWN s_C4 (score.report takes one screen_s)
    cs = rep["card_gates"]["canary_screens"]
    for k, v in _screens(units, floors).items():
        cs[k] = v
    rep["card_gates"]["canary_flagged"] = sorted(k for k, v in cs.items() if v.get("ok") is False)
    rep["run_root"] = str(ctx.run_root.resolve())
    rep["stopped_cards"] = sorted(stopped)
    return rep


def shares_tasks(shares: Mapping[str, float]) -> set[str]:
    return {
        t
        for t, k in (
            ("answer", "unsupported_share_answer"),
            ("consolidate", "unsupported_share_consolidate"),
        )
        if k in shares
    }


def step_d(ctx: Ctx) -> int:
    floors = ctx.read_json("floors.json")
    sizing = ctx.read_json("plant-sizing.json")
    c4 = ctx.read_json("c4.json")
    stopped = stops(ctx)
    shares = {k: v for k, v in _shares(sizing).items() if v is not None}
    units = main_units(ctx, **shares)
    run_main = filter_run(ctx.run, MAIN_REPEATS)
    pre = _screens(units, floors)
    why = S.unsupported_guard(
        sizing,
        sizing_root_populations=S.sizing_populations(ctx.pack, run_main),
        allowed_roots={str(ctx.run_root.resolve())},
        seed=ctx.seed,
        shares=S.plant_group_shares(**shares),
        screens=pre,
        required_root=c4.get("run_root"),
        card_params={
            g: (
                floors["s_C4"].get(g) or 0.0,
                _card_floors(floors).get(g, 0.0),
                _card_seats(floors).get(g, 0.0),
            )
            for g in ("A2", "B4")
        },
    )
    # a card already STOPPED at step c is not judged anyway; a sized card the guard refuses is reported as refused
    refused = sorted(
        g
        for g, w in why.items()
        if w
        and _card_of_gid(g) not in stopped
        and f"unsupported_share_{S.SIZING_POPULATIONS[g]}" in shares
    )
    for g in refused:
        ctx.log(f"REFUSED {g}: " + "; ".join(why[g]))
    ctx.write_json("refused.json", refused)
    tasks = shares_tasks(shares) - {t for c in stopped for t in CARD_TASKS[c]}
    tasks -= {t for t, g in S.CARD_OF_TASK.items() if g in refused}
    pu_units = [u for u in units if u.arm == PU and u.task in tasks]
    rows = judge(ctx, "d", pu_units, None)
    ctx.write_rows("verdicts-d.jsonl", rows)
    rep = pass2(ctx, rows)
    ctx.write_json("score-pass2.json", rep)
    verdicts = whole_verdicts(ctx)
    ctx.write_json("verdicts-whole.json", verdicts)
    for k, v in verdicts.items():
        if isinstance(v, dict) and "verdict" in v:
            ctx.log(f"WHOLE {k}: {v['verdict']}")
    return STOP_EXIT[frozenset(stopped | {_card_of_gid(g) for g in refused})]


def _card_of_gid(gid: str) -> str:
    return "A" if gid.startswith("A") else "B"


def _faults(ctx: Ctx, steps: Sequence[str]) -> list[str]:
    out = leg_faults(ctx.run_root) + turn_error_faults(ctx.run, MAIN_REPEATS)
    for s in steps:
        name = f"verdicts-{s}.jsonl"
        if ctx.path(name).exists():
            out += judge_faults(ctx.read_rows(name), s)
    return out


def whole_verdicts(ctx: Ctx) -> dict[str, Any]:
    """Main (r0 @ judging a), rerun (r1 @ judging b) and known-worse seats under each card's whole rule, with the
    item-resampled P_same of each; pure function of the frozen files."""
    floors = ctx.read_json("floors.json")
    stopped = stops(ctx)
    units = [u for u in main_units(ctx) if u.arm != PU]
    va, vb = ctx.read_rows("verdicts-a.jsonl"), ctx.read_rows("verdicts-b.jsonl")
    sa, sb = S.score_units(units, va), S.score_units(units, vb)
    c4_set = [r for r in sa if r["repeat"] == 0] + [r for r in sb if r["repeat"] == 1]
    run = filter_run(ctx.run, MAIN_REPEATS)
    meta = ctx.meta()
    faults = _faults(ctx, ("a", "b", "d"))
    out: dict[str, Any] = {"faults": faults, "stopped": sorted(stopped)}
    seats: dict[str, V.Seat] = {}
    if "A" not in stopped:
        seats["A_main"] = V.build_a(
            ctx.pack,
            sa,
            run.records,
            seat=("conv", 0),
            base=("isolation", 0),
            meta=meta,
            faults=faults,
        )
        seats["A_rerun"] = V.build_a(
            ctx.pack,
            sb,
            run.records,
            seat=("conv", 1),
            base=("isolation", 1),
            meta=meta,
            faults=faults,
        )
        seats["A_known_worse_isolation_in_seat"] = V.build_a(
            ctx.pack,
            c4_set,
            run.records,
            seat=("isolation", 0),
            base=("isolation", 1),
            meta=meta,
            faults=faults,
        )
    if "B" not in stopped:
        seats["B_main"] = V.build_b(
            ctx.pack,
            sa,
            run.records,
            run.texts,
            seat=("conv", 0),
            base=(AR.ARM_CONCATENATION, 0),
            faults=faults,
            b3_cannot_certify=bool(b3_cannot_certify(ctx)),
        )
        seats["B_rerun"] = V.build_b(
            ctx.pack,
            sb,
            run.records,
            run.texts,
            seat=("conv", 1),
            base=(AR.ARM_CONCATENATION, 1),
            faults=faults,
            b3_cannot_certify=bool(b3_cannot_certify(ctx)),
        )
        seats["B_known_worse_concatenation_in_seat"] = V.build_b(
            ctx.pack,
            sa,
            run.records,
            run.texts,
            seat=(AR.ARM_CONCATENATION, 0),
            base=(AR.ARM_CONCATENATION, 0),
            faults=faults,
            b3_cannot_certify=bool(b3_cannot_certify(ctx)),
        )
    for name, seat in seats.items():
        v = V.verdict(seat, floors, n_boot=ctx.n_boot, seed=ctx.seed)
        if not name.endswith("_rerun"):
            v["p_same"] = V.p_same(
                seat, floors, v["verdict"], n_outer=ctx.n_outer, n_inner=ctx.n_inner, seed=ctx.seed
            )
        out[name] = v
    return out


def step_e(ctx: Ctx) -> int:
    stopped = stops(ctx)
    run_h = filter_run(ctx.run, (HELDOUT_REPEAT,), arms=(AR.ARM_CONV,))
    if not run_h.turns(AR.ARM_CONV):
        raise Refused(f"no held-out conv repeat r{HELDOUT_REPEAT} in {ctx.run_root}")
    units = S.build_units(ctx.pack, run_h, derived_arms=(AR.ARM_CONCATENATION,), seed=ctx.seed)
    skip = {t for c in stopped for t in CARD_TASKS[c]}
    units = [u for u in units if u.task not in skip]
    rows = judge(ctx, "e", units, SALT_HELDOUT)
    ctx.write_rows("verdicts-e.jsonl", rows)
    res = heldout_verdicts(ctx)
    ctx.write_json("verdicts-heldout.json", res)
    for k, v in res.items():
        if isinstance(v, dict) and "verdict" in v:
            ctx.log(f"HELD-OUT {k}: {v['verdict']}")
    return STOP_EXIT[frozenset(stopped)]


def heldout_verdicts(ctx: Ctx) -> dict[str, Any]:
    floors = ctx.read_json("floors.json")
    stopped = stops(ctx)
    run_h = filter_run(ctx.run, (HELDOUT_REPEAT,), arms=(AR.ARM_CONV,))
    units_e = S.build_units(ctx.pack, run_h, derived_arms=(AR.ARM_CONCATENATION,), seed=ctx.seed)
    se = S.score_units(units_e, ctx.read_rows("verdicts-e.jsonl"))
    main = [u for u in main_units(ctx) if u.arm == AR.ARM_ISOLATION]
    s_iso = S.score_units(main, ctx.read_rows("verdicts-a.jsonl"))
    faults = leg_faults(ctx.run_root) + turn_error_faults(ctx.run, (HELDOUT_REPEAT,))
    faults += judge_faults(ctx.read_rows("verdicts-e.jsonl"), "e")
    out: dict[str, Any] = {"faults": faults, "stopped": sorted(stopped)}
    if "A" not in stopped:
        seat = V.build_a(
            ctx.pack,
            se + [r for r in s_iso if r["repeat"] == 0],
            run_h.records,
            seat=(AR.ARM_CONV, HELDOUT_REPEAT),
            base=(AR.ARM_ISOLATION, 0),
            meta=ctx.meta(),
            faults=faults,
        )
        out["A_heldout"] = V.verdict(seat, floors, n_boot=ctx.n_boot, seed=ctx.seed)
    if "B" not in stopped:
        seat = V.build_b(
            ctx.pack,
            se,
            run_h.records,
            run_h.texts,
            seat=(AR.ARM_CONV, HELDOUT_REPEAT),
            base=(AR.ARM_CONCATENATION, HELDOUT_REPEAT),
            faults=faults,
            b3_cannot_certify=bool(b3_cannot_certify(ctx)),
        )
        out["B_heldout"] = V.verdict(seat, floors, n_boot=ctx.n_boot, seed=ctx.seed)
    return out


def step_f(ctx: Ctx) -> int:
    res: dict[str, Any] = {}
    d1, d2 = RP.score_digest(pass2(ctx)), RP.score_digest(pass2(ctx))
    stored = RP.score_digest(ctx.read_json("score-pass2.json"))
    res["score_pass2"] = {
        "digest_1": d1,
        "digest_2": d2,
        "stored": stored,
        "identical": d1 == d2 == stored,
    }
    p1, p2 = pass2(ctx), pass2(ctx)
    for card, tasks in CARD_TASKS.items():

        def part(rep: Mapping[str, Any], tasks: frozenset[str] = tasks) -> Any:
            return {
                "per_unit": [r for r in rep["per_unit"] if r["task"] in tasks],
                "deterministic": rep["deterministic"],
            }

        a, b = V.digest(part(p1)), V.digest(part(p2))
        res[f"card_{card}_units"] = {"digest_1": a, "digest_2": b, "identical": a == b}
    w1 = V.digest(_canon(whole_verdicts(ctx)))
    w2 = V.digest(_canon(whole_verdicts(ctx)))
    ws = V.digest(_canon(ctx.read_json("verdicts-whole.json")))
    res["whole_verdicts"] = {
        "digest_1": w1,
        "digest_2": w2,
        "stored": ws,
        "identical": w1 == w2 == ws,
    }
    ctx.write_json("determinism.json", res)
    ok = all(v["identical"] for v in res.values())
    ctx.log(f"DETERMINISM byte-identical: {ok}")
    return 0 if ok else 1


def _canon(v: Mapping[str, Any]) -> dict[str, Any]:
    """The JSON round trip the stored file went through (so a fresh computation and the stored one compare)."""
    return json.loads(json.dumps(v, sort_keys=True, default=str))


# ------------------------------------------------------------------------------------------------ evidence


def _fmt(x: Any) -> str:
    if x is None:
        return "None"
    if isinstance(x, float):
        return f"{x:.3f}"
    return str(x)


def _gate_lines(v: Mapping[str, Any]) -> list[str]:
    out = []
    for gid, g in sorted((v.get("gates") or {}).items()):
        bits = [
            f"{k} {_fmt(g.get(k))}"
            for k in ("n", "mean", "lo", "hi", "rate", "wilson_lo", "wilson_hi", "bar")
            if k in g
        ]
        out.append(f"  gate {gid}: {g['verdict']} ({', '.join(bits)})")
    for cid, g in sorted((v.get("p1_cells") or {}).items()):
        out.append(
            f"  cell {cid}: {g['verdict']} (n {g['n']}, mean {_fmt(g['mean'])}, hi {_fmt(g['hi'])})"
        )
    for f in v.get("faults") or ():
        out.append(f"  fault: {f}")
    return out


def _pending(what: str) -> str:
    return f"PENDING REVIEW: {what} (no tool computes it; never filled in by this runbook)"


def write_evidence(ctx: Ctx) -> dict[str, Path]:
    ev = ctx.evidence
    written: dict[str, Path] = {}

    def put(rel: str, lines: Sequence[str]) -> None:
        p = ev / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        written[rel] = p

    stopped = stops(ctx)
    c1 = ctx.read_json("c1-irrelevance.json")
    floors = ctx.read_json("floors.json")
    c4 = ctx.read_json("c4.json")
    whole = ctx.read_json("verdicts-whole.json")
    held = (
        ctx.read_json("verdicts-heldout.json") if ctx.path("verdicts-heldout.json").exists() else {}
    )
    p2 = ctx.read_json("score-pass2.json")
    det = ctx.read_json("determinism.json")
    b3 = ctx.read_json("b3-subset.json")
    run_root = str(ctx.run_root)
    head = [f"run root {run_root}", f"pack {ctx.pack_path.name} sha256 {pack_sha(ctx.pack_path)}"]
    ignored = sorted(recorded_stops(ctx) & ctx.ignore_stops)
    if ignored:
        head.append(f"STOP IGNORED for card(s) {ignored} (probe-only dry run; NOT a reading)")
    # ---- C1 irrelevance
    for card, key in (
        ("A", "followup C1 rendering-only all turns"),
        ("B", "consolidate C1 rendering-only all items"),
    ):
        c = c1.get(card) or {"units": 0, "per_perturbation": {}, "all_identical": False}
        lines = [
            f"{key}: {'identical' if c['all_identical'] else 'NOT identical'} on {c['units']} stored conv "
            f"{'follow-up answers' if card == 'A' else 'consolidations'} (byte-identical judge view on {len(BYTE_IDENTICAL)} perturbations, view minus answer on {len(STRUCTURE_ONLY)}; zero model cost)",
            *head,
        ]
        for kind, cnt in c["per_perturbation"].items():
            how = (c.get("comparison") or {}).get(kind, "")
            lines.append(
                f"  perturbation {kind} ({how}): identical {cnt.get('identical', 0)} changed {cnt.get('changed', 0)}"
            )
        put(f"calibration/{CARD_NAME[card]}/c1-irrelevance.txt", lines)
    # ---- C1 attribution (deterministic part + PENDING)
    jo = floors.get("judge_only") or {}
    attr_a = [
        "followup C1 attribution by cause: deterministic part below; "
        + _pending("the attribution by cause"),
        *head,
        f"  replicate floor (C4: conv r0 judging a vs r1 judging b) NF_Q {_fmt(floors.get('NF_Q'))} NF_A2 {_fmt(floors.get('NF_A2'))}",
    ]
    for rk, f in sorted(jo.items()):
        attr_a.append(
            f"  judging-only floor (same units judged twice, {rk}) NF_Q {_fmt(f.get('NF_Q'))} NF_A2 {_fmt(f.get('NF_A2'))}"
        )
    attr_a += _attribution_records(ctx)
    put("calibration/followup/c1-attribution.txt", attr_a)
    attr_b = [
        "consolidate C1 attribution by cause: deterministic part below; "
        + _pending("the attribution by cause"),
        *head,
        f"  replicate floor NF_B1 {_fmt(floors.get('NF_B1'))} NF_B4 {_fmt(floors.get('NF_B4'))}",
    ]
    for rk, f in sorted(jo.items()):
        attr_b.append(
            f"  judging-only floor ({rk}) NF_B1 {_fmt(f.get('NF_B1'))} NF_B4 {_fmt(f.get('NF_B4'))}"
        )
    attr_b += _attribution_paths(ctx)
    put("calibration/consolidate/c1-attribution.txt", attr_b)
    # ---- C2
    c2 = c2_audit(ctx)
    p = ev / "calibration/consolidate/c2-frozen-audit.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(c2, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    written["calibration/consolidate/c2-frozen-audit.json"] = p
    p = ev / "pack/pack-manifest.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(ctx.read_json("pack-manifest.json"), indent=1, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    written["pack/pack-manifest.json"] = p
    # ---- C3
    kb = p2["card_gates"]["known_bad"]
    for card in ("A", "B"):
        name = CARD_NAME[card]
        if card in stopped:
            put(
                f"calibration/{name}/c3-verdicts.txt",
                [f"{name} C3 STOPPED (owner question): see stops.json", *head],
            )
            continue
        hv = held.get(f"{card}_heldout")
        kw = whole.get(
            "A_known_worse_isolation_in_seat"
            if card == "A"
            else "B_known_worse_concatenation_in_seat"
        )
        good_key = (
            "followup C3 known-good held-out conv replicate"
            if card == "A"
            else "consolidate C3 known-good held-out replicate"
        )
        bad_key = (
            "followup C3 known-bad isolation in conv seat"
            if card == "A"
            else "consolidate C3 known-bad concatenation in seat"
        )
        lines = [f"{good_key}: {hv['verdict'] if hv else 'NOT RUN'}", *head]
        if hv:
            lines += _gate_lines(hv)
        lines.append(f"{bad_key}: {kw['verdict'] if kw else 'NOT RUN'}")
        if kw:
            lines += _gate_lines(kw)
        lines.append("  planted known-bad arms (pass 2, each on its own gate; must read FAIL):")
        for k, v in sorted(kb.items()):
            gid = k.split(":")[1]
            if _card_of_gid(gid) == card:
                lines.append(f"    {k} -> {v['verdict']}")
        scr = p2["card_gates"]["canary_screens"]
        for k, v in sorted(scr.items()):
            base = k.split(":")[0]
            if (card == "B") == base.startswith("B"):
                lines.append(
                    f"    screen {k}: ok {v.get('ok')} n {v.get('n', v.get('units'))} share {_fmt(v.get('share'))}"
                )
        if card == "B":
            for rk, e in sorted(b3["per_repeat"].items()):
                lines.append(
                    f"    B3 clean subset (R-141-17) {rk}: clean n {e['clean_n']} of {e['corrections']} corrections; "
                    f"can fail {e['can_fail']}"
                )
            for x in b3.get("cannot_certify") or ():
                lines.append(
                    f"    B3 CANNOT CERTIFY (owner design question; Card B continued, B3 NO READING): {x}"
                )
        put(f"calibration/{name}/c3-verdicts.txt", lines)
    # ---- C4 repeat / rerun
    cal = c4.get("calibration") or {}
    p2_cal = RP.calibration(p2["per_unit"], c4.get("noise_floor_used"), c4.get("case_floors"))
    for card in ("A", "B"):
        name = CARD_NAME[card]
        if card in stopped:
            put(f"calibration/{name}/c4-repeat.txt", [f"{name} C4 STOPPED (owner question)", *head])
            put(f"calibration/{name}/c4-rerun.txt", [f"{name} C4 STOPPED (owner question)", *head])
            continue
        main_v = whole[f"{card}_main"]
        kw_name = (
            "A_known_worse_isolation_in_seat"
            if card == "A"
            else "B_known_worse_concatenation_in_seat"
        )
        worse = [(f"whole rule {kw_name}", whole[kw_name]["p_same"]["p_same"])]
        tasks = CARD_TASKS[card]
        for case, c in sorted(p2_cal.items()):
            if (
                c.get("role") == "known_worse"
                and c.get("task") in tasks
                and c.get("p_same") is not None
            ):
                worse.append((f"comparison {case} (pass 2, at the C4 floors)", c["p_same"]))
        pw = min(x for _n, x in worse)
        lines = [
            f"{name} C4 P_same known-better {main_v['p_same']['p_same']:.3f}",
            f"{name} C4 P_same known-worse {pw:.3f}",
            *head,
            f"  known-better = the MAIN reading ({card}_main) under the whole rule, observed {main_v['verdict']}; "
            f"{main_v['p_same']['n_outer']} item-resampled reruns, each read under the whole rule with an INNER "
            f"bootstrap of {main_v['p_same']['n_inner']} resamples (the observed verdict: {ctx.n_boot})",
            "  known-worse = the minimum of:",
            *[f"    {n}: {x:.3f}" for n, x in worse],
        ]
        if card == "A":
            lines += [
                f"followup C4 noise_floor AQ class Q {_fmt(floors.get('NF_Q'))}",
                f"followup C4 noise_floor AQ class S {_fmt(floors.get('NF_S'))}",
                f"followup C4 noise_floor AQ class TS {_fmt(floors.get('NF_TS'))}",
                f"followup C4 noise_floor faithfulness {_fmt(floors.get('NF_A2'))}",
                *[
                    f"followup C4 noise_floor AQ class Q P1 {lg} {_fmt(v)}"
                    for lg, v in sorted((floors.get("NF_P1") or {}).items())
                ],
                f"followup C4 s_C4 A2 {_fmt(floors['s_C4'].get('A2'))} seat A2 {_fmt(floors['seat'].get('A2'))}",
            ]
        else:
            lines += [
                f"consolidate C4 noise_floor completeness {_fmt(floors.get('NF_B1'))}",
                f"consolidate C4 noise_floor faithfulness {_fmt(floors.get('NF_B4'))}",
                f"consolidate C4 s_C4 B4 {_fmt(floors['s_C4'].get('B4'))} seat B4 {_fmt(floors['seat'].get('B4'))}",
            ]
        lines.append(
            f"  convask.repeat calibration on the C4 pair: {len(cal)} comparison cases (c4.json)"
        )
        put(f"calibration/{name}/c4-repeat.txt", lines)
        rr = whole[f"{card}_rerun"]
        put(
            f"calibration/{name}/c4-rerun.txt",
            [
                f"{name} C4 rerun judge-inclusive verdict: main r0 {main_v['verdict']}, rerun r1 {rr['verdict']}, "
                f"same {main_v['verdict'] == rr['verdict']}",
                *head,
                "  main = conv r0 judged by step a; rerun = conv r1 (fresh model calls) judged by step b (cache-off salt)",
                *_gate_lines(rr),
            ],
        )
    # ---- determinism
    for card in ("A", "B"):
        name = CARD_NAME[card]
        u = det[f"card_{card}_units"]
        ok = (
            u["identical"]
            and det["score_pass2"]["identical"]
            and det["whole_verdicts"]["identical"]
        )
        put(
            f"calibration/{name}/determinism.txt",
            [
                f"determinism {name} two rescorings: byte-identical {ok}",
                *head,
                f"  card units + deterministic metrics digest {u['digest_1']} / {u['digest_2']}",
                f"  pass-2 score.json digest {det['score_pass2']['digest_1']} / {det['score_pass2']['digest_2']} "
                f"stored {det['score_pass2']['stored']}",
                f"  whole verdicts digest {det['whole_verdicts']['digest_1']} / {det['whole_verdicts']['digest_2']}",
            ],
        )
    put("calibration/summary.txt", summary_lines(ctx))
    return written


def _attribution_records(ctx: Ctx) -> list[str]:
    """Interpreter reading and retrieval drift between the two C4 conv replicates (records only)."""
    recs = {
        (r["item_id"], int(r["repeat"]), str(r["turn"])): r
        for r in ctx.run.turns(AR.ARM_CONV)
        if int(r["repeat"]) in MAIN_REPEATS
    }
    kinds = same = 0
    gold_diff: list[float] = []
    for (iid, rep, turn), r in recs.items():
        if rep != 0 or turn in ("0", S.CONSOLIDATE):
            continue
        o = recs.get((iid, 1, turn))
        if o is None:
            continue
        kinds += 1
        same += int(
            (r.get("interpretation") or {}).get("kind")
            == (o.get("interpretation") or {}).get("kind")
        )
        g0, g1 = (
            S.deterministic(r).get("gold_cited_share"),
            S.deterministic(o).get("gold_cited_share"),
        )
        if g0 is not None and g1 is not None:
            gold_diff.append(abs(float(g0) - float(g1)))
    na = sum(1 for r in ctx.run.not_applicable() if int(r.get("repeat", -1)) in MAIN_REPEATS)
    return [
        f"  interpreter reading: kind identical across the replicates on {same} of {kinds} follow-ups",
        f"  retrieval drift proxy: mean |gold_cited_share r0 - r1| {_fmt(sum(gold_diff) / len(gold_diff) if gold_diff else None)} over {len(gold_diff)} follow-ups",
        f"  not-applicable records excluded (registered rule, counted): {na}",
    ]


def _attribution_paths(ctx: Ctx) -> list[str]:
    paths: dict[int, Counter[str]] = defaultdict(Counter)
    for r in ctx.run.turns(AR.ARM_CONV):
        if r.get("turn") == S.CONSOLIDATE and int(r["repeat"]) in MAIN_REPEATS:
            pieces = {str(d.get("piece") or "single") for d in AR.first_drafts(r)}
            paths[int(r["repeat"])]["single" if pieces <= {"single"} else "outline"] += 1
    return [
        f"  consolidation path r{k}: {dict(sorted(c.items()))}" for k, c in sorted(paths.items())
    ]


def c2_audit(ctx: Ctx) -> dict[str, Any]:
    """Card B C2 ITEM AUDIT: per repeat, conversations with every turn answered, and those whose ANSWERED checklist
    (union facts the frozen turn answers covered / partially covered, judge labels of step a / e) has >= 3 facts."""
    run = ctx.run
    by_rep: dict[str, Any] = {}
    va = ctx.read_rows("verdicts-a.jsonl")
    ve = ctx.read_rows("verdicts-e.jsonl") if ctx.path("verdicts-e.jsonl").exists() else []
    covered: dict[tuple[str, int], set[str]] = defaultdict(set)
    for v in va + ve:
        if v.get("task") != "answer" or v.get("arm") != AR.ARM_CONV or not v.get("ok"):
            continue
        iid, rep = v["uid"].split("#")[0], int(v["uid"].split("#")[1][1:])
        for c in v["verdict"]["checklist"]:
            if c["label"] in ("covered", "partial"):
                covered[(iid, rep)].add(str(c["id"]))
    for rep in sorted({int(r["repeat"]) for r in run.turns(AR.ARM_CONV)}):
        ans = V.answered_items(ctx.pack, run.records, run.texts, rep)
        ge3 = 0
        for it in ctx.pack:
            if it.consolidate is None or it.item_id not in ans:
                continue
            union = {f.fact_id for f in J.union_facts(it)}
            ge3 += int(len(union & covered[(it.item_id, rep)]) >= 3)
        by_rep[f"r{rep}"] = {"all_turns_answered": len(ans), "answered_checklist_ge3": ge3}
    main = by_rep.get("r0", {"all_turns_answered": 0})
    return {
        "answered_items": main["all_turns_answered"],
        "items": len(ctx.pack),
        "consolidations": sum(1 for it in ctx.pack if it.consolidate),
        "by_repeat": by_rep,
        "corrections_in_pack": sum(
            len(it.consolidate.corrections) for it in ctx.pack if it.consolidate
        ),
        "corrections_fable_audited": _correction_audit(),
    }


#: the pack lane's counts-only record of the Fable keep / fix / drop audit of every corrected conversation
CORRECTION_AUDIT = (
    Path(__file__).resolve().parents[3]
    / "eval/reports/session-141/conv-ask/pack/run/correction-audit.json"
)


def _correction_audit(path: Path = CORRECTION_AUDIT) -> Any:
    """Card B C2: the committed audit record's counts (never re-derived here); PENDING REVIEW when absent."""
    if not path.exists():
        return _pending(
            "the Fable audit of every correction (pack/run/correction-audit.json is missing)"
        )
    rec = json.loads(path.read_text(encoding="utf-8"))
    keys = (
        "corrections_in_pack",
        "corrections_by_audit_decision",
        "fixes_by_class",
        "unaudited",
        "pack_sha256",
    )
    return {k: rec[k] for k in keys if k in rec}


def summary_lines(ctx: Ctx) -> list[str]:
    out = [f"conv-ask reading summary (counts only), run root {ctx.run_root}"]
    st = ctx.read_json("stops.json") if ctx.path("stops.json").exists() else {}
    out.append(f"stops: {json.dumps(st, sort_keys=True)}")
    if ctx.path("budget.json").exists():
        out.append(f"budget: {json.dumps(ctx.read_json('budget.json'), sort_keys=True)}")
    for s in ("a", "b", "d", "e"):
        p = ctx.path(f"verdicts-{s}.jsonl")
        if p.exists():
            rows = ctx.read_rows(p.name)
            out.append(
                f"step {s}: judged {len(rows)} ok {sum(1 for r in rows if r.get('ok'))} cached "
                f"{sum(1 for r in rows if r.get('cached'))}"
            )
    for name in ("verdicts-whole.json", "verdicts-heldout.json"):
        if ctx.path(name).exists():
            for k, v in sorted(ctx.read_json(name).items()):
                if isinstance(v, dict) and "verdict" in v:
                    ps = (v.get("p_same") or {}).get("p_same")
                    out.append(
                        f"{k}: {v['verdict']}" + (f" (P_same {ps:.3f})" if ps is not None else "")
                    )
    if ctx.path("score-pass2.json").exists():
        kb = ctx.read_json("score-pass2.json")["card_gates"]["known_bad"]
        out.append(
            f"known_bad: {sum(1 for v in kb.values() if v['fails'])} of {len(kb)} FAIL as required"
        )
    if ctx.path("determinism.json").exists():
        out.append(
            f"determinism: {all(v['identical'] for v in ctx.read_json('determinism.json').values())}"
        )
    return out


def step_g(ctx: Ctx) -> int:
    written = write_evidence(ctx)
    for rel in sorted(written):
        ctx.log(f"EVIDENCE {rel}")
    return STOP_EXIT[stops(ctx)]


STEP_FN: dict[str, Callable[[Ctx], int]] = {
    "pre": step_pre,
    "a": step_a,
    "b": step_b,
    "c": step_c,
    "d": step_d,
    "e": step_e,
    "f": step_f,
    "g": step_g,
}


def run_steps(ctx: Ctx, steps: Sequence[str]) -> int:
    """Run ``steps`` in :data:`STEPS` order; a STOP (exit 21-23) is reported and the run continues with the other
    card only (each later step skips the stopped card); a refusal or a failed determinism check stops the run."""
    ctx.out.mkdir(parents=True, exist_ok=True)
    rc = 0
    for s in [x for x in STEPS if x in steps]:
        ctx.log(f"== STEP {s}")
        try:
            r = STEP_FN[s](ctx)
        except Refused as e:
            ctx.log(f"REFUSED step {s}: {e}")
            return e.exit_code
        if r in STOP_EXIT.values() and r:
            rc = r
            continue
        if r:
            return r
    return rc


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - live judge
    ap = argparse.ArgumentParser(description="conv-ask reading runbook")
    ap.add_argument("--run-root", type=Path, required=True)
    ap.add_argument("--pack", type=Path, required=True)
    ap.add_argument("--pack-meta", type=Path, default=None)
    ap.add_argument(
        "--out",
        type=Path,
        default=None,
        help="the runbook's working dir (default <run-root>/reading)",
    )
    ap.add_argument(
        "--evidence", type=Path, default=CONV_ASK, help="where the card evidence files go"
    )
    ap.add_argument("--steps", default=",".join(STEPS))
    ap.add_argument("--approved-cost", type=Path, default=APPROVED_COST)
    ap.add_argument("--manifest-counts", type=Path, default=MANIFEST_COUNTS)
    ap.add_argument("--n-outer", type=int, default=2000)
    a = ap.parse_args(argv)
    ctx = Ctx(
        run_root=a.run_root,
        pack_path=a.pack,
        meta_path=a.pack_meta,
        out=a.out or (a.run_root / "reading"),
        evidence=a.evidence,
        judge_factory=live_judge_factory,
        approved_cost=a.approved_cost,
        manifest_counts=a.manifest_counts,
        n_outer=a.n_outer,
        log=lambda m: print(m, flush=True),
    )
    return run_steps(ctx, [s.strip() for s in a.steps.split(",") if s.strip()])


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
